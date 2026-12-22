"""Atualização automática pelas releases do GitHub.

O mascote confere a release mais recente ao abrir. Se ela for mais nova que esta instalação, ele
fecha, um processo solto troca os arquivos, atualiza as dependências e abre o mascote de novo. O
servidor MCP e os atalhos usam a mesma pasta, então passam a usar a versão nova junto.

    python -m piu.updater            confere e atualiza agora (atualizar.cmd)
    python -m piu.updater --check    só confere

Usa só a biblioteca padrão e não importa o pacote: a troca dos arquivos roda pelo Python base,
depois de o mascote fechar, porque um programa aberto prende os arquivos do ambiente virtual.

Numa pasta clonada com o git, as versões são lidas pelo próprio git (``git ls-remote``), com o login que o
usuário já usa no GitHub: assim um repositório privado também se atualiza. Sem o git, ou se ele falhar, a
consulta vai à API do GitHub sem login, que só enxerga repositórios públicos.

Regras de segurança:
- Só instala uma release publicada (nem rascunho, nem pré-lançamento) do repositório ``REPO``. Pelo git, a
  release é a etiqueta ``vX.Y.Z``: rascunho não cria etiqueta, e pré-lançamento leva sufixo (``-rc1``).
- Numa pasta clonada com o git, só avança (fast-forward) e só se não houver mudança local: uma
  cópia de desenvolvimento nunca é sobrescrita.
- Se a atualização das dependências falhar, volta os arquivos para a versão anterior.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

REPO = "Luis01Felipe/piu"
API = "https://api.github.com/repos/{repo}/releases/latest"
REPO_API = "https://api.github.com/repos/{repo}"
ZIPBALL = "https://api.github.com/repos/{repo}/zipball/{tag}"
GIT_URL = "https://github.com/{repo}.git"
PAGE = "https://github.com/{repo}/releases/tag/{tag}"
ROOT = Path(__file__).resolve().parents[2]
STATE = "update.json"  # dentro da pasta de registros
LOG = "update.log"
CHECK_EVERY = 6 * 3600  # segundos entre uma conferência e outra, com o mascote aberto
MAX_ZIP = 300 * 1024 * 1024
TAG = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?")
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # o git e o uv não abrem janela de terminal
AGENT = "piu-updater"


class UpdateError(RuntimeError):
    """A conferência ou a atualização não pôde ser feita. A mensagem é para o usuário."""


@dataclass
class Release:
    tag: str  # como está no GitHub, por exemplo "v1.4.0"
    version: str  # "1.4.0"
    url: str = ""  # página da release


@dataclass
class Found:
    """O que a conferência achou. Sem ``release``, não há nada mais novo que ``current``."""

    current: str
    release: Release | None = None
    kind: str = ""  # "git" ou "zip": como esta instalação é atualizada
    blocked: str = ""  # por que a release não pode ser instalada sozinha


# ------------------------------------------------------------------ versões
def parse_version(text: str) -> tuple[int, int, int] | None:
    """``v1.4.0`` vira ``(1, 4, 0)``. None para o que não é uma versão simples."""
    match = TAG.fullmatch(str(text or "").strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def installed_version(root: str | os.PathLike = ROOT) -> str:
    """A versão dos arquivos que estão na pasta, lida do código sem importá-lo."""
    places = ((Path(root) / "src" / "piu" / "__init__.py", r'^__version__\s*=\s*"([^"]+)"'),
              (Path(root) / "pyproject.toml", r'^version\s*=\s*"([^"]+)"'))  # versões antigas só tinham esta
    for path, pattern in places:
        try:
            match = re.search(pattern, path.read_text(encoding="utf-8"), flags=re.M)
        except OSError:
            continue
        if match:
            return match.group(1)
    return "0.0.0"


def is_newer(candidate: str, current: str) -> bool:
    new, old = parse_version(candidate), parse_version(current)
    return new is not None and (old is None or new > old)


def repo_visible(repo: str = REPO, api: str = "", timeout: float = 8.0) -> bool:
    """False só quando o GitHub diz que o repositório não existe para quem não fez login (privado)."""
    request = urllib.request.Request((api or REPO_API).format(repo=repo),
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            return True
    except urllib.error.HTTPError as exc:
        return exc.code != 404
    except OSError:
        return True  # sem resposta não dá para afirmar que é privado


def latest_release(repo: str = REPO, api: str = API, timeout: float = 8.0, repo_api: str = "") -> Release | None:
    """A release mais recente publicada no GitHub, pela API sem login. None se o repositório ainda não tem
    nenhuma. Repositório privado é erro: sem login, o GitHub responde como se ele não existisse."""
    request = urllib.request.Request(
        api.format(repo=repo), headers={"Accept": "application/vnd.github+json", "User-Agent": AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read(2_000_000).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            if repo_visible(repo, repo_api, timeout):
                return None
            raise UpdateError("o repositório é privado, e sem login o GitHub não mostra as versões dele") from exc
        raise UpdateError(f"o GitHub respondeu com o erro {exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise UpdateError(f"não consegui falar com o GitHub ({exc})") from exc
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "")
    version = parse_version(tag)
    if version is None:  # só nomes simples chegam aos comandos do git
        return None
    url = str(data.get("html_url") or "")
    return Release(tag, ".".join(map(str, version)), url if url.startswith("https://github.com/") else "")


def git_release(repo: str = REPO, remote: str = GIT_URL, cwd: str | os.PathLike = ROOT,
                timeout: float = 60.0) -> Release | None:
    """A versão mais nova pelas etiquetas ``vX.Y.Z`` do repositório, lidas pelo git com o login do usuário.
    None se não há nenhuma. Levanta UpdateError se o git não conseguiu ler o repositório."""
    code, out = _git(cwd, "ls-remote", "--tags", "--refs", remote.format(repo=repo), timeout=timeout)
    if code != 0:
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        fatal = [line for line in lines if line.lower().startswith("fatal:")]
        detail = (fatal or lines or [str(code)])[0][:200]
        raise UpdateError(f"o git não conseguiu ler as versões ({detail})")
    best: tuple[tuple[int, int, int], str] | None = None
    for line in out.splitlines():
        _sha, _tab, ref = line.partition("\t")
        tag = ref.strip()[len("refs/tags/"):] if ref.strip().startswith("refs/tags/") else ""
        version = parse_version(tag) if tag == tag.strip() else None
        if version is not None and (best is None or version > best[0]):
            best = (version, tag)
    if best is None:
        return None
    return Release(best[1], ".".join(map(str, best[0])), PAGE.format(repo=repo, tag=best[1]))


def same_refs(root: str | os.PathLike, first: str, second: str, timeout: float = 60.0) -> bool:
    """True quando os dois endereços servem as mesmas referências (ramos, etiquetas e as dos pull requests,
    que só o repositório original tem). É como o git reconhece um repositório renomeado e privado, que a
    API sem login não mostra."""
    answers = []
    for remote in (first, second):
        code, out = _git(root, "ls-remote", remote, timeout=timeout)
        refs = {line.strip() for line in out.splitlines() if "\t" in line}
        if code != 0 or not refs:
            return False
        answers.append(refs)
    return answers[0] == answers[1]


# ------------------------------------------------------------------ estado
def read_state(log_dir: str | os.PathLike) -> dict:
    try:
        data = json.loads((Path(log_dir) / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(log_dir: str | os.PathLike, **changes) -> dict:
    state = read_state(log_dir)
    state.update(changes)
    try:
        os.makedirs(log_dir, exist_ok=True)
        temp = Path(log_dir) / (STATE + ".tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, Path(log_dir) / STATE)
    except OSError:
        pass
    return state


def _log(log_dir: str | os.PathLike, text: str) -> None:
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(Path(log_dir) / LOG, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%d/%m/%Y %H:%M:%S')}  {text}\n")
    except OSError:
        pass


# ------------------------------------------------------------------ comandos
def _run(args: list[str], cwd: str | os.PathLike, timeout: float = 120.0) -> tuple[int, str]:
    env = {key: value for key, value in os.environ.items() if key.upper() != "__PYVENV_LAUNCHER__"}
    env["GIT_TERMINAL_PROMPT"] = "0"  # sem senha guardada, o git falha em vez de ficar esperando
    env["GCM_INTERACTIVE"] = "never"  # e o Git Credential Manager não abre janela de login
    try:
        done = subprocess.run(
            args, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, stdin=subprocess.DEVNULL, env=env, creationflags=NO_WINDOW)
    except FileNotFoundError:
        return 127, f"{args[0]} não encontrado"
    except subprocess.TimeoutExpired:
        return 124, f"{args[0]} demorou demais"
    except OSError as exc:
        return 126, str(exc)
    return done.returncode, ((done.stdout or "") + (done.stderr or "")).strip()


def _git(root: str | os.PathLike, *args: str, timeout: float = 120.0) -> tuple[int, str]:
    return _run(["git", *args], root, timeout)


def same_repo(url: str, repo: str) -> bool:
    """True quando o endereço do ``origin`` é o repositório ``dono/nome`` no GitHub."""
    text = url.strip().lower().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    slug = repo.lower()
    return text.endswith("github.com/" + slug) or text.endswith("github.com:" + slug)


def github_slug(url: str) -> str:
    """O ``dono/nome`` de um endereço do GitHub (https ou ssh), ou vazio."""
    text = url.strip().rstrip("/")
    if text.lower().endswith(".git"):
        text = text[:-4]
    for marker in ("github.com/", "github.com:"):
        at = text.lower().rfind(marker)
        if at >= 0:
            parts = text[at + len(marker):].split("/")
            if len(parts) == 2 and all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in parts):
                return "/".join(parts)
    return ""


def canonical_repo(slug: str, api: str = REPO_API, timeout: float = 8.0) -> str:
    """O nome atual de um repositório no GitHub. Um repositório renomeado responde com o nome novo, então uma
    pasta clonada pelo endereço antigo é reconhecida sem guardar nomes antigos aqui. Vazio se não deu."""
    request = urllib.request.Request(api.format(repo=slug),
                                     headers={"Accept": "application/vnd.github+json", "User-Agent": AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read(2_000_000).decode("utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("full_name") or "") if isinstance(data, dict) else ""


def install_kind(root: str | os.PathLike = ROOT, repo: str = REPO, resolve=canonical_repo,
                 mirror=same_refs) -> tuple[str, str]:
    """Como esta pasta é atualizada (``git`` ou ``zip``) e, se não puder ser, o motivo."""
    root = Path(root)
    if shutil.which("uv") is None:
        return "", "o uv não está no PATH"
    if not (root / ".git").exists():
        return "zip", ""
    if shutil.which("git") is None:
        return "git", "a pasta foi clonada com o git, mas o git não está no PATH"
    code, out = _git(root, "status", "--porcelain", "--untracked-files=no")
    if code != 0:
        return "git", "o git não conseguiu ler esta pasta"
    if out:
        return "git", "esta pasta tem mudanças locais no código (cópia de desenvolvimento)"
    if repo:
        code, out = _git(root, "remote", "get-url", "origin")
        if code != 0:
            return "git", f"esta pasta não foi clonada de github.com/{repo}"
        if not same_repo(out, repo):
            # Endereço de quando o repositório tinha outro nome: o GitHub diz o nome atual, e o origin passa a usá-lo.
            # Repositório privado: a API sem login não responde, mas o git, com o login, lê os dois endereços.
            slug = github_slug(out)
            name = resolve(slug) if slug else ""
            if not slug or (name.lower() != repo.lower()
                            and (name or not mirror(root, out.strip(), GIT_URL.format(repo=repo)))):
                return "git", f"esta pasta não foi clonada de github.com/{repo}"
            _git(root, "remote", "set-url", "origin", GIT_URL.format(repo=repo))
    return "git", ""


def _download(url: str, target: Path, timeout: float = 60.0) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": AGENT})
    size = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, open(target, "wb") as handle:
            while True:
                block = response.read(1 << 16)
                if not block:
                    break
                size += len(block)
                if size > MAX_ZIP:
                    raise UpdateError("o arquivo da release é grande demais")
                handle.write(block)
    except (OSError, ValueError) as exc:
        raise UpdateError(f"não consegui baixar a release ({exc})") from exc
    if not zipfile.is_zipfile(target):
        raise UpdateError("o arquivo baixado não é um zip")


def zip_path(log_dir: str | os.PathLike, tag: str) -> Path:
    return Path(log_dir) / f"update-{tag}.zip"


def prepare(release: Release, kind: str, root: str | os.PathLike = ROOT, log_dir: str | os.PathLike = "",
            repo: str = REPO, zipball: str = ZIPBALL) -> str:
    """Traz a release para perto sem trocar nenhum arquivo em uso. Devolve o motivo, se não der."""
    if parse_version(release.tag) is None:
        return "a release tem um nome que não é uma versão"
    if kind == "git":
        ref = f"refs/tags/{release.tag}"
        code, out = _git(root, "fetch", "--quiet", "--force", "origin", f"{ref}:{ref}", timeout=180)
        if code != 0:
            return f"não consegui baixar a release com o git ({out.splitlines()[-1] if out else code})"
        if _git(root, "merge-base", "--is-ancestor", "HEAD", ref)[0] != 0:
            return "esta pasta tem commits que a release não tem (cópia de desenvolvimento)"
        return ""
    try:
        os.makedirs(log_dir, exist_ok=True)
        _download(zipball.format(repo=repo, tag=release.tag), zip_path(log_dir, release.tag))
    except (UpdateError, OSError) as exc:
        return str(exc)
    return ""


def newest(root: str | os.PathLike = ROOT, repo: str = REPO, api: str = API, remote: str = GIT_URL) -> Release | None:
    """A versão mais nova publicada: pelo git, numa pasta clonada (vê repositório privado com o login do
    usuário), e pela API do GitHub sem login quando não há git ou ele falha."""
    by_git = ""
    if (Path(root) / ".git").exists() and shutil.which("git") is not None:
        try:
            return git_release(repo, remote, root)
        except UpdateError as exc:
            by_git = str(exc)
    try:
        return latest_release(repo, api)
    except UpdateError as exc:
        raise UpdateError(f"{exc}; {by_git}" if by_git else str(exc)) from exc


def find(log_dir: str | os.PathLike, root: str | os.PathLike = ROOT, repo: str = REPO, api: str = API,
         zipball: str = ZIPBALL, remote: str = GIT_URL) -> Found:
    """Confere o GitHub e deixa a release pronta para instalar. Levanta UpdateError sem internet."""
    current = installed_version(root)
    release = newest(root, repo, api, remote)
    write_state(log_dir, checked=time.time(), latest=release.version if release else "")
    if release is None or not is_newer(release.version, current):
        return Found(current)
    kind, blocked = install_kind(root, repo)
    if not blocked:
        blocked = prepare(release, kind, root, log_dir, repo, zipball)
    return Found(current, release, kind, blocked)


# ------------------------------------------------------------------ instalar
def _sync(root: Path, log_dir: str | os.PathLike, tries: int = 3, wait: float = 4.0) -> tuple[bool, str]:
    """``uv sync --locked``. Repete se um programa ainda aberto estiver prendendo um arquivo."""
    out = ""
    for attempt in range(tries):
        code, out = _run(["uv", "sync", "--locked"], root, timeout=1800)
        _log(log_dir, f"uv sync (tentativa {attempt + 1}): código {code}")
        if code == 0:
            return True, ""
        if attempt + 1 < tries:
            time.sleep(wait)
    lines = [line for line in out.splitlines() if line.strip()]
    return False, lines[-1][:300] if lines else "o uv falhou"


def _members(archive: zipfile.ZipFile, root: Path) -> list[tuple[zipfile.ZipInfo, Path]]:
    """Os arquivos do zip e onde cada um cai. O zip do GitHub traz tudo dentro de uma pasta só."""
    base = root.resolve()
    pairs = []
    for info in archive.infolist():
        parts = Path(info.filename.replace("\\", "/")).parts[1:]
        if info.is_dir() or not parts:
            continue
        target = (base / Path(*parts)).resolve()
        if base not in target.parents:  # caminho que sairia da pasta do projeto
            raise UpdateError("o zip da release tem um caminho inválido")
        pairs.append((info, target))
    if not any(target == base / "pyproject.toml" for _info, target in pairs):
        raise UpdateError("o zip da release não parece ser deste projeto")
    return pairs


def _apply_zip(tag: str, root: Path, log_dir: str | os.PathLike, sync) -> tuple[bool, str]:
    source = zip_path(log_dir, tag)
    backup = Path(log_dir) / "update-backup"
    shutil.rmtree(backup, ignore_errors=True)
    saved: list[tuple[Path, Path]] = []
    try:
        with zipfile.ZipFile(source) as archive:
            pairs = _members(archive, root)
            for info, target in pairs:
                if target.is_file():  # guarda o que vai ser trocado, para poder voltar
                    copy = backup / target.relative_to(root.resolve())
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, copy)
                    saved.append((copy, target))
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as data, open(target, "wb") as handle:
                    shutil.copyfileobj(data, handle)
        ok, detail = sync(root, log_dir)
    except (OSError, zipfile.BadZipFile, UpdateError) as exc:
        ok, detail = False, str(exc)
    if not ok:
        for copy, target in saved:
            try:
                shutil.copy2(copy, target)
            except OSError:
                pass
        if saved:
            sync(root, log_dir)
    shutil.rmtree(backup, ignore_errors=True)
    try:
        source.unlink()
    except OSError:
        pass
    return ok, detail


def _apply_git(tag: str, root: Path, log_dir: str | os.PathLike, sync) -> tuple[bool, str]:
    ref = f"refs/tags/{tag}"
    code, old = _git(root, "rev-parse", "HEAD")
    if code != 0:
        return False, "o git não conseguiu ler esta pasta"
    code, out = _git(root, "status", "--porcelain", "--untracked-files=no")
    if code != 0 or out:
        return False, "esta pasta tem mudanças locais no código"
    code, out = _git(root, "merge", "--ff-only", "--quiet", ref)
    _log(log_dir, f"git merge --ff-only {ref}: código {code} {out[-200:]}")
    if code != 0:
        return False, "o git não conseguiu avançar para a release"
    ok, detail = sync(root, log_dir)
    if not ok:  # a pasta estava limpa e só avançou: voltar ao commit anterior não perde nada
        _git(root, "reset", "--hard", "--quiet", old.strip())
        _log(log_dir, f"voltei para {old.strip()[:12]}")
        sync(root, log_dir)
    return ok, detail


def apply(tag: str, kind: str, root: str | os.PathLike = ROOT, log_dir: str | os.PathLike = "",
          sync=_sync) -> tuple[bool, str]:
    """Troca os arquivos pela release ``tag`` e atualiza as dependências. Grava o resultado no estado."""
    root = Path(root)
    version = parse_version(tag)
    before = installed_version(root)
    if version is None:
        ok, detail = False, "a release tem um nome que não é uma versão"
    else:
        _log(log_dir, f"atualizando de {before} para {tag} ({kind})")
        ok, detail = (_apply_git if kind == "git" else _apply_zip)(tag, root, log_dir, sync)
        if ok and is_newer(tag, installed_version(root)):
            ok, detail = False, "os arquivos não mudaram de versão"
    _log(log_dir, "atualização concluída" if ok else f"atualização desfeita: {detail}")
    write_state(log_dir, result={
        "tag": tag, "version": ".".join(map(str, version)) if version else tag, "from": before,
        "ok": ok, "detail": detail, "when": time.time(), "seen": False,
    })
    return ok, detail


# ------------------------------------------------------------------ processo solto
def wait_for_exit(pid: int, timeout: float = 40.0) -> bool:
    """Espera o processo ``pid`` (o mascote) fechar. True se ele fechou dentro do prazo."""
    if pid <= 0:
        return True
    if sys.platform != "win32":
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            time.sleep(0.2)
        return False
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not handle:
        return True  # já fechou
    try:
        return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), int(timeout * 1000)) == 0
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def relaunch(root: str | os.PathLike, arguments: list[str]) -> bool:
    """Abre o mascote pelo código que está na pasta agora (o novo, se a atualização deu certo)."""
    python = Path(root) / ".venv" / "Scripts" / "python.exe"
    if not python.is_file():
        return False
    env = {key: value for key, value in os.environ.items()
           if key.upper() not in ("__PYVENV_LAUNCHER__", "PIU_WINDOWLESS")}
    try:
        subprocess.Popen([str(python), "-m", "piu.launch", *arguments], cwd=str(root), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=NO_WINDOW, close_fds=True)
    except OSError:
        return False
    return True


def spawn_apply(release: Release, kind: str, log_dir: str | os.PathLike, pid: int, arguments: list[str],
                root: str | os.PathLike = ROOT) -> bool:
    """Sobe o processo solto que instala a release depois de o processo ``pid`` fechar."""
    from . import launch  # só o mascote chama esta função, de dentro do pacote

    # O Python base, isolado (-I) e sem o ambiente virtual: nada do .venv fica preso enquanto o uv o atualiza.
    exe, _extra = launch.windowless()
    env = {key: value for key, value in os.environ.items() if key.upper() != "__PYVENV_LAUNCHER__"}
    argv = [exe, "-I", str(Path(__file__).resolve()), "apply", "--tag", release.tag, "--kind", kind,
            "--root", str(root), "--logs", str(log_dir), "--wait", str(pid), "--relaunch", *arguments]
    detached = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    for flags in (detached | 0x01000000, detached):  # com e sem CREATE_BREAKAWAY_FROM_JOB
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             cwd=str(root), env=env, creationflags=flags, close_fds=True)
            return True
        except OSError:
            continue
    return False


def _option(args: list[str], name: str, default: str = "") -> str:
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default


def _apply_main(args: list[str]) -> int:
    root = Path(_option(args, "--root", str(ROOT)))
    log_dir = _option(args, "--logs", str(root / "logs"))
    tag, kind = _option(args, "--tag"), _option(args, "--kind", "git")
    closed = wait_for_exit(int(_option(args, "--wait", "0") or 0))
    if not closed:
        _log(log_dir, "o mascote não fechou a tempo: a atualização ficou para depois")
        write_state(log_dir, result={"tag": tag, "version": tag.lstrip("v"), "from": installed_version(root),
                                     "ok": False, "detail": "o mascote não fechou a tempo", "when": time.time(),
                                     "seen": False})
        return 1
    time.sleep(1.0)  # os processos filhos do mascote (o chat e o servidor MCP dele) terminam de fechar
    ok, _detail = apply(tag, kind, root, log_dir)
    if "--relaunch" in args:
        relaunch(root, args[args.index("--relaunch") + 1:])
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["apply"]:
        return _apply_main(args[1:])
    log_dir = str(ROOT / "logs")
    print(f"Versão instalada: {installed_version()}")
    try:
        found = find(log_dir)
    except UpdateError as exc:
        print(f"Não consegui conferir: {exc}.", file=sys.stderr)
        return 1
    if found.release is None:
        print("Você já tem a versão mais recente.")
        return 0
    print(f"Versão disponível: {found.release.version}  {found.release.url}")
    if found.blocked:
        print(f"Não atualizei: {found.blocked}.", file=sys.stderr)
        return 1
    if "--check" in args:
        return 0
    print("Atualizando (alguns minutos se as dependências mudaram)...")
    ok, detail = apply(found.release.tag, found.kind, ROOT, log_dir)
    write_state(log_dir, result=dict(read_state(log_dir).get("result") or {}, seen=True))
    if not ok:
        print(f"A atualização falhou e foi desfeita: {detail}.", file=sys.stderr)
        print("Feche o mascote e o app do Claude e rode de novo.", file=sys.stderr)
        return 1
    print(f"Atualizado para a versão {found.release.version}.")
    print("Feche e abra o mascote e o app do Claude para eles usarem a versão nova.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
