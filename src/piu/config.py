"""Configuração do servidor.

Os valores padrão ficam aqui. Para alterar, crie um ``config.json`` na raiz do
projeto (veja ``config.example.json``) ou aponte a variável de ambiente
``PIU_CONFIG`` para outro arquivo.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Settings:
    # --- Tela ---
    screenshot_max_edge: int = 1568  # maior lado da imagem enviada ao Claude
    screenshot_jpeg_quality: int = 80

    # --- Câmera ---
    camera_index: int = 0
    camera_width: int = 640
    camera_height: int = 480

    # --- Gestos (comandam só o mascote: moldura, passar a mão e poses seguradas) ---
    gesture_confidence: float = 0.7
    gesture_autostart: bool = False
    gesture_show_preview: bool = True
    gesture_preview_width: int = 360

    # --- Convivência Claude x usuário ---
    # Depois de uma ação do Claude, ele é considerado "no controle" por este tempo (segundos).
    claude_priority_seconds: float = 1.5

    # --- Atalhos globais ---
    hotkey_pause_claude: str = "ctrl+alt+f12"
    hotkey_toggle_gestures: str = "ctrl+alt+f11"
    # Atalhos do mascote. Teclas F evitam conflito com AltGr + letra do teclado ABNT2.
    hotkey_mascot: str = "ctrl+alt+f8"  # mostra/minimiza
    hotkey_chat: str = "ctrl+alt+f9"  # abre o chat com o cursor no campo de texto
    hotkey_mic: str = "ctrl+alt+f10"  # liga o microfone (aperte de novo para enviar na hora)
    hotkey_annotate: str = "ctrl+alt+f7"  # marca e comenta regiões da tela
    hotkey_selection: str = "ctrl+alt+f6"  # leva o texto selecionado para o chat

    # --- Mascote ---
    # Com true, a "janelinha" dos gestos é o mascote (câmera, chat, comandos). Com false, o preview simples.
    mascot_enabled: bool = True
    # Antigo: modelo do chat com o Claude. Hoje a escolha fica em chat_models; este valor só é lido
    # quando chat_models ainda não tem o Claude.
    mascot_model: str = ""
    # Tamanho da interface do mascote: escala (0.8 a 1.6) e tamanho do painel, em pixels na escala 1.
    mascot_scale: float = 1.0
    mascot_panel_width: int = 400
    mascot_panel_height: int = 620
    # Como o mascote estava ao fechar, para abrir do mesmo jeito: lugar na tela (canto de baixo, à direita,
    # em pixels da área de trabalho; vazio = canto do monitor principal), painel aberto e gestos ligados.
    mascot_position: list = field(default_factory=list)
    mascot_panel_open: bool = True
    mascot_gestures_on: bool = False
    # O nome do seu mascote: aparece no painel e a IA atende por ele. Vazio = "Piu".
    mascot_name: str = ""
    # A aparência do mascote (Ajustes > Aparência). Cor do corpo: coral, azul, verde, lilas, mostarda,
    # grafite ou uma cor "#RRGGBB"; olhos: redondos, grandes, ovais ou pontinhos; acessório: oculos, bone,
    # fone, gravata ou vazio; modelo: piu, orelhudo, orelhinha, cacho, pinguim, asas, pelucia ou original.
    # Vazio = o padrão (Piu azul, olhos redondos, sem acessório).
    mascot_color: str = ""
    mascot_eyes: str = ""
    mascot_accessory: str = ""
    mascot_design: str = ""
    # Fala as respostas do chat em voz alta (botão Voz).
    mascot_speak_replies: bool = True

    # --- Chat: provedor de IA, modelo e inteligência ---
    # Quem responde no chat: "claude" (Claude Code), "codex" (Codex CLI), "ollama" ou "lmstudio".
    chat_provider: str = "claude"
    # Modelo e nível de inteligência escolhidos em cada provedor. Vazio = o padrão do provedor.
    # O mascote grava estes valores quando você escolhe no menu do compositor.
    chat_models: dict = field(default_factory=dict)
    chat_efforts: dict = field(default_factory=dict)
    # Modelos que a lista do provedor mostra, mas que a conta não pode usar (o Claude Code lista o Fable
    # até para quem não tem acesso). O mascote grava aqui quando a IA recusa o modelo e o esconde da
    # lista por 7 dias, por provedor e plano: {"claude:Claude Pro|claude-fable-5-2": "AAAA-MM-DD"}.
    chat_unavailable_models: dict = field(default_factory=dict)
    # Skills (pastas com SKILL.md). No Claude e no Codex, as que você já tem neles; nos modelos locais,
    # as de ~/.claude/skills, ~/.codex/skills, <projeto>/skills e das pastas de skill_dirs (separadas por ;).
    chat_skills: bool = True
    # Modo automático: a IA age sem pedir aprovação a cada passo. No Claude, quem aprova ou barra cada
    # ação é a verificação de segurança do Claude Code; nas outras IAs, o mascote ainda confirma o que
    # é difícil de desfazer (apagar, desligar, encerrar processos, webcam).
    chat_auto: bool = False
    # Quantos passos (chamadas ao modelo) a IA dá numa mesma mensagem antes de parar para você conferir
    # o andamento. Ao parar, "continue" segue de onde parou. 0 = sem limite.
    chat_max_steps: int = 250
    # A IA pode ler as outras conversas deste computador (as do mascote e as sessões do Claude Code).
    chat_history: bool = True
    skill_dirs: str = ""
    # Claude: carrega também os servidores MCP e conectores da sua conta do Claude Code. Dá mais
    # ferramentas, mas cada conversa começa com um contexto bem maior e gasta mais do plano.
    chat_user_mcps: bool = False
    # O chat do Claude controla o Chrome (ou Edge) pela extensão Claude in Chrome: abre páginas, lê o texto
    # delas, preenche formulários. Sem a extensão, nada muda.
    chat_browser: bool = True
    # Modelos locais: arquivo dos servidores MCP do mascote, no formato {"mcpServers": {...}}. Vazio =
    # <projeto>/mcp.json. Os que você cola na aba MCPs ficam nele.
    mcp_config: str = ""
    # Modelos locais: servidores MCP ligados ("on") e desligados ("off"), pelo nome. Os do arquivo do mascote
    # vêm ligados; os encontrados no Claude Code, no app do Claude e no LM Studio vêm desligados.
    mcp_enabled: dict = field(default_factory=dict)
    # Endereço dos servidores locais. Vazio = o padrão (Ollama 127.0.0.1:11434, LM Studio 127.0.0.1:1234).
    ollama_host: str = ""
    lmstudio_host: str = ""
    # Modelos locais: tamanho do contexto pedido ao servidor, em tokens. A conversa é resumida
    # sozinha quando chega a 75% disso. Mais contexto usa mais memória da placa de vídeo.
    local_context_tokens: int = 16384
    # Codex: caminho do executável (vazio = o que estiver no PATH), quando pedir aprovação
    # ("untrusted" pergunta tudo o que não for só leitura) e a caixa de areia (vazio = a do seu config.toml).
    codex_path: str = ""
    codex_approval_policy: str = "untrusted"
    codex_sandbox: str = ""

    # --- Microfone (Whisper local) ---
    stt_model: str = "small"  # tiny, base, small, medium (models/whisper-<tamanho>)
    stt_device: str = "cpu"  # "cuda" exige as bibliotecas cuDNN/cuBLAS instaladas
    stt_language: str = "pt"  # vazio = detectar
    # Depois da fala, este tanto de silêncio encerra a gravação.
    stt_silence_seconds: float = 1.0
    # Em falas longas a pausa tolerada cresce até este valor (dá tempo de pensar no meio do ditado).
    stt_long_silence_seconds: float = 2.0
    # Duração máxima de uma gravação.
    stt_max_seconds: float = 300.0
    # Envia a mensagem ditada sem esperar o Enter.
    stt_autosend: bool = True
    # --- Modo conversa ---
    # Depois de responder em voz alta, o mascote ouve de novo sem você pedir, e dá para interromper a
    # resposta falando por cima. Liga e desliga em Ajustes ou no menu de gestos.
    talk_mode: bool = False
    # Dizer "Oi {nome do mascote}" abre o mascote e o microfone, como "Ok Google". O microfone fica aberto
    # o tempo todo, mas o áudio não sai do computador e só o começo de cada fala é transcrito.
    wake_word: bool = False
    # Falar por cima da voz do mascote interrompe a resposta (o microfone fica aberto enquanto ele fala).
    talk_barge_in: bool = True
    # No modo conversa, este tanto de silêncio encerra a sua fala (o ditado comum usa stt_silence_seconds).
    talk_silence_seconds: float = 0.7
    # Depois de responder, quanto tempo o mascote espera você começar a falar antes de fechar o microfone.
    talk_wait_seconds: float = 8.0
    # Claude: fala curta, que não pede nada ao computador, vai para este modelo, mais rápido, com esta
    # inteligência. O resto fica com o modelo escolhido no chat. Vazio = sempre o modelo escolhido.
    talk_model: str = "haiku"
    talk_effort: str = "medium"
    # Pose segurada -> comando do mascote ("mic", "chat", "mascot", "annotate", "capture", "talk"). {} desliga.
    mascot_gesture_commands: dict = field(default_factory=lambda: {"rock": "mic", "pinky": "chat"})
    # Mão aberta parada abre o menu de gestos, em que o número de dedos escolhe a opção.
    mascot_gesture_menu: bool = True
    # A IA trabalha nas janelas sem usar o seu mouse nem o seu teclado, sempre que o programa permite. Desligado,
    # ela traz a janela para a frente e usa os seus, à vista.
    quiet_first: bool = True
    # Uma tela invisível que a IA abriu e não usa há este tempo fecha sozinha, com os programas dela.
    screen_idle_minutes: float = 5.0
    # --- Contas do Piu ---
    # Um navegador só do Piu, em que você entra nas suas contas uma vez. A IA o usa numa tela invisível, sem tocar
    # no seu. Entrar sozinho: a IA pede e o navegador preenche a senha que você salvou nele (ela nunca vê a senha).
    accounts_login: bool = False
    # Preencher o código temporário que o site mandou por e-mail ou num aviso do Windows. A IA não vê o código.
    accounts_codes: bool = False
    # Onde procurar o código: "gmail", "outlook" ou o endereço da sua caixa de entrada na web.
    accounts_mail: str = "gmail"
    # Pasta desse navegador. Vazio = .piu/contas, na sua pasta de usuário.
    accounts_folder: str = ""
    # --- Tarefas ---
    # As tarefas agendadas só rodam com o computador acordado. Ligado, o Windows não suspende sozinho enquanto o Piu
    # estiver aberto e houver uma tarefa ligada. A tela pode apagar.
    tasks_awake: bool = False
    # Atualização automática: ao abrir, o mascote confere a release mais recente no GitHub e, se houver
    # uma mais nova, instala e reabre. Desligado, ele só confere quando você pede em Ajustes.
    auto_update: bool = True

    # --- Voz ---
    tts_voice: str = ""  # trecho do nome da voz; vazio = primeira voz pt-BR
    tts_rate: int = 1  # -10 a 10
    tts_volume: int = 100  # 0 a 100

    # --- Arquivos ---
    model_path: str = field(default_factory=lambda: str(PROJECT_ROOT / "models" / "hand_landmarker.task"))
    log_dir: str = field(default_factory=lambda: str(PROJECT_ROOT / "logs"))


def config_path() -> str:
    return os.environ.get("PIU_CONFIG") or str(PROJECT_ROOT / "config.json")


def save_settings(changes: dict) -> str:
    """Grava as chaves alteradas no config.json, preservando as demais. Retorna o caminho."""
    path = config_path()
    data: dict = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    data.update(changes)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return path


def load_settings() -> Settings:
    settings = Settings()
    path = config_path()
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"[piu] config ignorada ({path}): {exc}", file=sys.stderr)
            return settings
        known = {f.name: f for f in fields(Settings)}
        for key, value in data.items():
            if key not in known:
                print(f"[piu] chave de config desconhecida: {key}", file=sys.stderr)
                continue
            default = getattr(settings, key)
            try:
                if isinstance(default, bool):
                    value = bool(value)
                elif isinstance(default, int):
                    value = int(value)
                elif isinstance(default, float):
                    value = float(value)
                elif isinstance(default, dict):
                    value = {str(k): str(v) for k, v in dict(value).items()}
                elif isinstance(default, list):
                    if not isinstance(value, list):
                        raise TypeError("não é uma lista")
                    value = [int(v) for v in value]
                else:
                    value = str(value)
            except (TypeError, ValueError):
                print(f"[piu] valor inválido para {key}: {value!r}", file=sys.stderr)
                continue
            setattr(settings, key, value)
    return settings
