"""Synchronous MCP stdio transport. Only a negotiated client form can confirm."""
import contextlib
import hashlib
import json
import os
import secrets
import sys
import time


VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
CONFIRM = {"type": "object", "properties": {
    "confirm": {"type": "boolean", "title": "AWR · 이 작업을 승인합니다"}
}, "required": ["confirm"]}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate field")
    return data


def _refusal(item):
    """Name a reply that did not approve, for the audit log only. It never grants anything."""
    result = item.get("result")
    if "error" in item:
        return None, None, "client_error"
    if not isinstance(result, dict):
        return None, None, "invalid_response"
    action, content = result.get("action"), result.get("content")
    if action == "decline":
        return action, None, "declined"
    if action == "cancel":
        return action, None, "cancelled"
    if action == "accept":
        if isinstance(content, dict) and set(content) == {"confirm"} and content["confirm"] is False:
            return action, False, "not_confirmed"
        return action, None, "invalid_response"
    return None, None, "invalid_response"


def serve(tool_definitions, dispatch, reader=None, writer=None, audit=None, fault=None):
    """Serve one client. dispatch(name, arguments, ask) must validate its arguments.

    audit(name, arguments, event) stores each form request and its outcome. It must raise
    when it cannot store one, which stops that request. fault(name, error) is told of an error
    that dispatch did not expect. What it does, or that it fails, changes nothing of the answer.
    """
    reader = sys.stdin.buffer if reader is None else reader
    writer = sys.stdout.buffer if writer is None else writer
    names = {t["name"] for t in tool_definitions}
    version = None
    ready = forms = False

    def send(**fields):
        data = json.dumps(dict(jsonrpc="2.0", **fields), ensure_ascii=False)
        writer.write((data + "\n").encode("utf-8", errors="backslashreplace"))
        writer.flush()

    def error(rid, code, message):
        send(id=rid, error={"code": code, "message": message})

    def messages():
        for line in reader:
            try:
                frame = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
            except (ValueError, RecursionError):
                error(None, -32700, "Parse error")
                continue
            if (not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0"
                    or ("id" in frame and type(frame["id"]) not in (int, str))):
                error(None, -32600, "Invalid request")
                continue
            if frame.get("method") == "ping" and "id" in frame:
                send(id=frame["id"], result={})
            else:
                yield frame

    frames = messages()

    def ask(message):
        if not forms:
            raise ValueError("이 클라이언트에서 확인 양식을 사용할 수 없어 실행을 보류했습니다.")
        prompt_id = ask.request_id = "awr-" + secrets.token_hex(12)  # Lets a record name its approval.
        # The form names the position. Searching the text could hit a project or check name.
        at = getattr(message, "request_id_at", None)
        if type(at) is int and 0 <= at <= len(message):
            message = message[:at] + prompt_id + message[at:]
        else:
            message = f"{message}\n\n요청 ID  {prompt_id}"

        def note(**event):
            if audit is not None:
                audit(name, args, dict(event, request_id=prompt_id))

        params = {"message": message, "requestedSchema": CONFIRM}
        if version == "2025-11-25":
            params["mode"] = "form"
        # The request is on record before the form leaves. A request with no outcome line
        # only says that no response was recorded: the form may still be waiting, the process
        # may have ended, or the line may be missing. It never means that it was approved.
        note(event="request", message_hash=hashlib.sha256(
            message.encode("utf-8", errors="backslashreplace")).hexdigest())
        began = time.monotonic()
        send(id=prompt_id, method="elicitation/create", params=params)
        action = confirmed = None
        reason = "connection_closed"
        for item in frames:
            method = item.get("method")
            if method == "notifications/cancelled":
                detail = item.get("params")
                if isinstance(detail, dict) and detail.get("requestId") in (rid, prompt_id):
                    reason = "request_cancelled"
                    break
            if "method" in item:
                if "id" in item:
                    error(item["id"], -32001, "Waiting for a user decision")
                continue
            if item.get("id") != prompt_id:
                continue
            result = item.get("result")
            action, confirmed, reason = _refusal(item)
            if ("error" not in item and isinstance(result, dict)
                    and result.get("action") == "accept"):
                content = result.get("content")
                if (isinstance(content, dict) and set(content) == {"confirm"}
                        and content["confirm"] is True):
                    action, confirmed, reason = "accept", True, None
            break
        # The outcome is stored before the caller acts on it. If that fails, nothing runs.
        note(event="response", action=action, confirmed=confirmed, approved=reason is None,
             reason=reason, duration_ms=round((time.monotonic() - began) * 1000))
        if reason is None:
            return True
        raise ValueError("승인되지 않아 이번 요청을 중단했습니다.")

    for msg in frames:
        rid, op, params = msg.get("id"), msg.get("method"), msg.get("params", {})
        if rid is None:
            if op == "notifications/initialized" and version:
                ready = True
            continue
        if not op:  # Late response to a cancelled elicitation.
            continue
        if not isinstance(params, dict):
            error(rid, -32602, "Invalid parameters")
        elif op == "initialize" and version is None:
            requested = params.get("protocolVersion")
            caps = params.get("capabilities", {})
            if not isinstance(requested, str) or not isinstance(caps, dict):
                error(rid, -32602, "Invalid initialize")
                continue
            version = requested if requested in VERSIONS else VERSIONS[0]
            forms_cap = caps.get("elicitation")
            forms = (version in VERSIONS[:2] and isinstance(forms_cap, dict)
                     and (not forms_cap or isinstance(forms_cap.get("form"), dict)))
            send(id=rid, result={"protocolVersion": version, "capabilities": {"tools": {}},
                                 "serverInfo": {"name": "awr", "version": "0.3.0"}})
        elif not ready:
            error(rid, -32002, "Not initialized")
        elif op == "tools/list":
            send(id=rid, result={"tools": tool_definitions})
        elif op == "tools/call":
            name, args = params.get("name"), params.get("arguments", {})
            if not isinstance(name, str) or name not in names or not isinstance(args, dict):
                error(rid, -32602, "Unknown tool or invalid arguments")
                continue
            failed = True
            try:
                with open(os.devnull, "w", encoding="utf-8") as sink, contextlib.redirect_stdout(sink):
                    reply = dispatch(name, args, ask)
                text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
                failed = False
            except ValueError as exc:
                text = str(exc)
            except Exception as unexpected:
                text = "도구 처리 중 오류가 발생했습니다. 상태를 확인하고 자동 재시도하지 마세요."
                if fault is not None:
                    try:
                        fault(name, unexpected)
                    except Exception:  # The record is a help. A folder that cannot be written stops nothing.
                        pass
            send(id=rid, result={"content": [{"type": "text", "text": text}], "isError": failed})
        else:
            error(rid, -32601, "Method not found")
