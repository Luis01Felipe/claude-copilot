"""Imitação do ``codex app-server`` para os testes: fala o mesmo JSON-RPC por stdio, sem rede.

Segue o protocolo documentado em codex-rs/app-server/README.md. Grava o que recebeu no arquivo
indicado por FAKE_CODEX_LOG, para o teste conferir.
"""

import json
import os
import sys

LOG = os.environ.get("FAKE_CODEX_LOG")
pending = {}  # id do pedido de aprovação -> texto do turno


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def record(method: str, params: dict) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"method": method, "params": params}, ensure_ascii=False) + "\n")


def finish_turn(decision: str) -> None:
    send({"method": "item/agentMessage/delta", "params": {"itemId": "msg_1", "delta": "Olá"}})
    send({"method": "item/agentMessage/delta", "params": {"itemId": "msg_1", "delta": " mundo"}})
    send({"method": "item/completed", "params": {"item": {
        "type": "agentMessage", "id": "msg_1", "text": f"Olá mundo ({decision})"}}})
    send({"method": "turn/completed", "params": {"turn": {"id": "turn_1", "status": "completed"}}})


def main() -> None:
    if sys.argv[1:2] != ["app-server"]:
        sys.exit(2)
    for line in sys.stdin.buffer:
        message = json.loads(line.decode("utf-8"))
        method, params, request_id = message.get("method"), message.get("params") or {}, message.get("id")
        if method is None:  # resposta a um pedido de aprovação
            if request_id in pending:
                pending.pop(request_id)
                record("approval/response", message.get("result") or message.get("error") or {})
                finish_turn((message.get("result") or {}).get("decision", "erro"))
            continue
        record(method, params)
        if method == "initialize":
            send({"id": request_id, "result": {"userAgent": "fake-codex/0.0"}})
        elif method == "initialized":
            pass
        elif method == "model/list":
            send({"id": request_id, "result": {"data": [
                {"id": "gpt-5.2-codex", "model": "gpt-5.2-codex", "displayName": "GPT-5.2-Codex",
                 "description": "Para tarefas de código", "isDefault": True, "defaultReasoningEffort": "medium",
                 "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "medium"},
                                               {"reasoningEffort": "high"}]},
                {"id": "gpt-5.2", "model": "gpt-5.2", "displayName": "GPT-5.2", "description": "Uso geral",
                 "supportedReasoningEfforts": [{"reasoningEffort": "minimal"}, {"reasoningEffort": "high"}]},
                {"id": "interno", "model": "interno", "displayName": "Interno", "hidden": True},
            ], "nextCursor": None}})
        elif method == "skills/list":
            send({"id": request_id, "result": {"data": [{"cwd": ".", "errors": [], "skills": [
                {"name": "planilha", "description": "Monta planilhas", "path": "C:/skills/planilha/SKILL.md",
                 "enabled": True},
                {"name": "desligada", "description": "Não aparece", "enabled": False}]}]}})
        elif method == "account/read":
            send({"id": request_id, "result": {"account": {"type": "chatgpt", "planType": "plus"}}})
        elif method == "thread/start":
            send({"id": request_id, "result": {"thread": {"id": "thr_1"}}})
        elif method == "thread/resume":
            if params.get("threadId") == "thr_perdida":
                send({"id": request_id, "error": {"code": -32000, "message": "thread not found"}})
            else:
                send({"id": request_id, "result": {"thread": {"id": params.get("threadId")}}})
        elif method == "thread/compact/start":
            send({"id": request_id, "result": {}})
            send({"method": "thread/compacted", "params": {"threadId": params.get("threadId")}})
        elif method == "turn/interrupt":
            send({"id": request_id, "result": {}})
            send({"method": "turn/completed", "params": {"turn": {"id": "turn_1", "status": "interrupted"}}})
        elif method == "turn/start":
            text = " ".join(item.get("text", "") for item in params.get("input", []) if item.get("type") == "text")
            send({"id": request_id, "result": {"turn": {"id": "turn_1", "status": "inProgress"}}})
            send({"method": "turn/started", "params": {"turn": {"id": "turn_1"}}})
            if "falhe" in text:
                send({"method": "error", "params": {"error": {"message": "limite de uso atingido"}, "willRetry": False}})
                send({"method": "turn/completed", "params": {"turn": {
                    "id": "turn_1", "status": "failed", "error": {"message": "limite de uso atingido"}}}})
            elif "espere" in text:
                pass  # fica em andamento até o turn/interrupt
            else:
                send({"method": "item/started", "params": {"item": {
                    "type": "mcpToolCall", "id": "mcp_1", "server": "claude-gesture", "tool": "screenshot",
                    "arguments": {}}}})
                send({"method": "item/started", "params": {"item": {
                    "type": "commandExecution", "id": "cmd_1", "command": "Remove-Item teste.txt"}}})
                pending[900] = text
                send({"id": 900, "method": "item/commandExecution/requestApproval", "params": {
                    "threadId": "thr_1", "turnId": "turn_1", "itemId": "cmd_1", "reason": "altera arquivos"}})
        else:
            send({"id": request_id, "error": {"code": -32601, "message": f"método desconhecido: {method}"}})


if __name__ == "__main__":
    main()
