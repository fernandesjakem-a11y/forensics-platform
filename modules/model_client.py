"""Request structured analysis from the configured local or cloud model provider."""

import http.client
import json
import os
from datetime import timezone
from email.utils import parsedate_to_datetime


def ai_provider():
    return os.getenv("AI_PROVIDER", "ollama").strip().lower()


def model_name():
    provider = ai_provider()
    if provider == "openai":
        return os.getenv("OPENAI_MODEL", "").strip() or "gpt-4.1-mini"
    if provider != "ollama":
        return ""
    model = os.getenv("OLLAMA_MODEL", "").strip()
    return model if not model.lower().endswith(("-cloud", ":cloud")) else ""


class ModelError(Exception):
    status_code = 502


class OpenAILimitError(ModelError):
    status_code = 429


def read_model_stream(response):
    """Collect bounded Ollama content fragments until the final message confirms completion."""
    fragments = []
    total = 0
    limit = 256 * 1024
    while line := response.readline(limit + 1):
        if len(line) > limit:
            raise ValueError("Oversized Ollama message.")
        chunk = json.loads(line)
        if not isinstance(chunk, dict):
            raise ValueError("Invalid Ollama message.")
        if chunk.get("error"):
            raise ModelError(f"Ollama stopped generation. {str(chunk['error'])[:500]}")
        fragment = chunk["message"]["content"]
        if not isinstance(fragment, str):
            raise ValueError("Invalid Ollama content.")
        total += len(fragment)
        if total > limit:
            raise ValueError("Oversized Ollama reply.")
        fragments.append(fragment)
        if chunk.get("done") is True:
            result = json.loads("".join(fragments))
            if not isinstance(result, dict):
                raise ValueError("Invalid response format.")
            return result
    raise ModelError("Ollama disconnected before finishing the response. Check the service and retry.")


def openai_schema(schema):
    """Use the common strict-schema subset; both providers share result validation."""
    result = {key: schema[key] for key in ("type", "enum", "required") if key in schema}
    if "properties" in schema:
        result["properties"] = {key: openai_schema(value) for key, value in schema["properties"].items()}
        result["additionalProperties"] = False
    if "items" in schema:
        result["items"] = openai_schema(schema["items"])
    return result


def openai_limit_message(response):
    try:
        body = json.loads(response.read(8192))
    except ValueError:
        body = {}
    error = body.get("error") if isinstance(body, dict) else None
    error = error if isinstance(error, dict) else {}
    explanations = {
        "credit_balance_exhausted": "OpenAI API credits are exhausted. Check the organization's API billing balance.",
        "project_spend_limit_exceeded": "The OpenAI project reached its spend limit. Check this API key's project settings.",
        "organization_spend_limit_exceeded": "The OpenAI organization reached its spend limit. Check its API billing limits.",
        "organization_usage_limit_exceeded": "The OpenAI organization reached its usage limit. Check its approved API limits.",
        "insufficient_quota": "OpenAI reports insufficient API quota. Check the API organization's credits and usage limits.",
        "billing_hard_limit_reached": "OpenAI reports a billing limit. Check the organization's API billing limits.",
    }
    for value in (error.get("code"), error.get("type")):
        if isinstance(value, str):
            if value in explanations:
                return explanations[value]
            if value in ("rate_limit_exceeded", "rate_limit_error", "slow_down", "tokens", "requests"):
                delay = (response.getheader("Retry-After") or "").strip()
                if delay.isascii() and delay.isdigit() and len(delay) <= 9:
                    return f"OpenAI rate limit reached. Retry in {int(delay)} seconds."
                try:
                    when = parsedate_to_datetime(delay)
                    if when.tzinfo:
                        return f"OpenAI rate limit reached. Retry after {when.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S UTC}."
                except (ValueError, TypeError, OverflowError):
                    pass
                return "OpenAI rate limit reached. Wait before retrying, or reduce the number of selected records."
    return "OpenAI returned HTTP 429 without a recognized cause. Check the API project's usage and limits."


def openai_reply(model, messages, schema):
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        raise ModelError("Set OPENAI_API_KEY in the Flask environment and restart Flask.")
    client = http.client.HTTPSConnection("api.openai.com", timeout=120)
    try:
        client.request("POST", "/v1/chat/completions", json.dumps({
            "model": model, "messages": messages, "store": False, "max_completion_tokens": 1600,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "forensic_analysis", "strict": True, "schema": openai_schema(schema),
            }},
        }), {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        response = client.getresponse()
        if response.status == 429:
            raise OpenAILimitError(openai_limit_message(response))
        if response.status != 200:
            hints = {401: "Check the API key.", 403: "Check project access to the model.",
                     404: "Check OPENAI_MODEL and project access.",
                     400: "Check that the configured model supports structured chat completions."}
            raise ModelError(f"OpenAI returned HTTP {response.status}. {hints.get(response.status, 'Retry later.')}")
        data = json.loads(response.read(256 * 1024 + 1))
        choice = data["choices"][0]
        if choice["message"].get("refusal") or choice.get("finish_reason") != "stop":
            raise ModelError("OpenAI could not complete this analysis. Review the selection and retry.")
        result = json.loads(choice["message"]["content"])
        if not isinstance(result, dict):
            raise ValueError("Invalid OpenAI response")
        return result
    finally:
        client.close()


def structured_reply(model, messages, schema):
    if ai_provider() == "openai":
        return openai_reply(model, messages, schema)
    # Socket inactivity limit, including model loading and prompt evaluation before the first token.
    client = http.client.HTTPConnection("127.0.0.1", 11434, timeout=600)
    try:
        client.request("POST", "/api/chat", json.dumps({
            "model": model, "messages": messages, "stream": True, "format": schema,
            "options": {"num_predict": 700, "temperature": 0.1},
        }), {"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            try:
                body = json.loads(response.read(8192))
                reason = body.get("error") if isinstance(body, dict) else None
            except (ValueError, UnicodeError):
                reason = None
            detail = str(reason)[:500] if reason else "No further details returned."
            raise ModelError(f"Ollama returned HTTP {response.status} for {model}. {detail}")
        return read_model_stream(response)
    finally:
        client.close()
