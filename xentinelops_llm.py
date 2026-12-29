"""Text chat providers for XentinelOps."""

import argparse
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from http.client import HTTPException
import json
import math
from time import perf_counter
from typing import Literal, Protocol, TypedDict
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5:1.5b"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_OUTPUT_TOKENS = 128


class ChatMessage(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class ChatUsage:
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    server_duration_ns: int | None = None


@dataclass(frozen=True)
class ChatResult:
    text: str
    model: str
    usage: ChatUsage | None = None
    latency_ms: float = 0.0


class ChatProvider(Protocol):
    def chat(self, messages: Sequence[ChatMessage]) -> ChatResult: ...


class ProviderError(RuntimeError):
    """A provider could not return a completed text reply."""


class MockProvider:
    def chat(self, messages: Sequence[ChatMessage]) -> ChatResult:
        return ChatResult(text="READY", model="mock")


@dataclass(frozen=True)
class OllamaProvider:
    base_url: str = DEFAULT_URL
    model: str = DEFAULT_MODEL
    timeout: float = DEFAULT_TIMEOUT
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    response_schema: dict | None = None

    def __post_init__(self) -> None:
        url = urlsplit(self.base_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.query or url.fragment:
            raise ValueError("Ollama URL must be an HTTP(S) base URL without a query or fragment")
        if not self.model.strip():
            raise ValueError("Ollama model must not be empty")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("Ollama timeout must be a positive number of seconds")
        if type(self.max_output_tokens) is not int or self.max_output_tokens <= 0:
            raise ValueError("Ollama output token limit must be a positive integer")

    def chat(self, messages: Sequence[ChatMessage]) -> ChatResult:
        request = Request(
            self.base_url.rstrip("/") + "/api/chat",
            data=json.dumps({
                "model": self.model,
                "messages": list(messages),
                "stream": False,
                **({"format": self.response_schema} if self.response_schema is not None else {}),
                "options": {"num_predict": self.max_output_tokens},
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        start = perf_counter()
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read())
        except HTTPError as exc:
            exc.close()
            raise ProviderError(f"Ollama returned HTTP {exc.code}") from exc
        except TimeoutError as exc:
            raise ProviderError(f"Ollama request timed out (timeout {self.timeout:g}s)") from exc
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise ProviderError(f"Ollama request timed out (timeout {self.timeout:g}s)") from exc
            raise ProviderError(f"Ollama connection failed: {exc.reason}") from exc
        except (OSError, HTTPException) as exc:
            raise ProviderError(f"Ollama connection failed: {exc}") from exc
        except (ValueError, RecursionError) as exc:
            raise ProviderError("Ollama returned invalid JSON") from exc
        return _parse_reply(payload, (perf_counter() - start) * 1000)


def _optional_count(payload: dict, key: str) -> int | None:
    value = payload.get(key)
    if value is not None and (type(value) is not int or value < 0):
        raise ProviderError(f"Provider returned an invalid {key}")
    return value


def _parse_reply(payload: object, latency_ms: float) -> ChatResult:
    if not isinstance(payload, dict) or payload.get("done") is not True or "error" in payload:
        raise ProviderError("Ollama returned an invalid or incomplete chat reply")
    model = payload.get("model")
    message = payload.get("message")
    if not isinstance(model, str) or not model.strip() or not isinstance(message, dict):
        raise ProviderError("Ollama returned a chat reply without a model or message")
    text = message.get("content")
    if message.get("role") != "assistant" or not isinstance(text, str):
        raise ProviderError("Ollama returned an invalid assistant message")

    usage = ChatUsage(
        prompt_tokens=_optional_count(payload, "prompt_eval_count"),
        output_tokens=_optional_count(payload, "eval_count"),
        server_duration_ns=_optional_count(payload, "total_duration"),
    )
    return ChatResult(text, model, usage if usage != ChatUsage() else None, latency_ms)


class BedrockProvider:
    def __init__(
        self,
        model_id: str,
        *,
        region: str | None = None,
        profile: str | None = None,
        connect_timeout: float = 5.0,
        read_timeout: float = DEFAULT_TIMEOUT,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    ) -> None:
        if not model_id.strip():
            raise ValueError("Bedrock requires a model or inference profile ID")
        if any(not math.isfinite(timeout) or timeout <= 0 for timeout in (connect_timeout, read_timeout)):
            raise ValueError("Bedrock timeouts must be positive numbers of seconds")
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ValueError("Bedrock output token limit must be a positive integer")

        self.model_id = model_id
        self.region = region
        self.profile = profile
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.max_output_tokens = max_output_tokens
        self._client = None

    def chat(self, messages: Sequence[ChatMessage]) -> ChatResult:
        try:
            import boto3
            from botocore import exceptions
            from botocore.config import Config
        except ImportError as exc:
            raise ProviderError("Install requirements-bedrock.txt to use Bedrock") from exc

        system = []
        conversation = []
        for message in messages:
            role = message["role"]
            block = {"text": message["content"]}
            if role == "system" and not conversation:
                system.append(block)
            elif role in ("user", "assistant"):
                conversation.append({"role": role, "content": [block]})
            else:
                raise ValueError("Bedrock system messages must precede the user and assistant messages")
        if not conversation:
            raise ValueError("Bedrock requires at least one user or assistant message")

        request = {
            "modelId": self.model_id,
            "messages": conversation,
            "inferenceConfig": {"maxTokens": self.max_output_tokens},
        }
        if system:
            request["system"] = system

        start = perf_counter()
        try:
            if self._client is None:
                session = boto3.Session(profile_name=self.profile, region_name=self.region)
                self._client = session.client(
                    "bedrock-runtime",
                    config=Config(
                        connect_timeout=self.connect_timeout,
                        read_timeout=self.read_timeout,
                        retries={"mode": "standard", "total_max_attempts": 1},
                    ),
                )
            response = self._client.converse(**request)
        except (
            exceptions.NoCredentialsError,
            exceptions.PartialCredentialsError,
            exceptions.CredentialRetrievalError,
            exceptions.TokenRetrievalError,
            exceptions.UnauthorizedSSOTokenError,
            exceptions.SSOTokenLoadError,
            exceptions.ProfileNotFound,
        ) as exc:
            raise ProviderError(f"Bedrock AWS credentials unavailable ({type(exc).__name__})") from exc
        except (exceptions.ConnectTimeoutError, exceptions.ReadTimeoutError) as exc:
            raise ProviderError("Bedrock request timed out") from exc
        except exceptions.ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code in ("ExpiredToken", "ExpiredTokenException", "InvalidClientTokenId", "UnrecognizedClientException"):
                raise ProviderError(f"Bedrock AWS credentials rejected ({code})") from exc
            if code in ("AccessDenied", "AccessDeniedException"):
                raise ProviderError(f"Bedrock access denied ({code})") from exc
            if code in ("Throttling", "ThrottlingException", "TooManyRequestsException"):
                raise ProviderError(f"Bedrock request throttled ({code})") from exc
            if code == "ModelTimeoutException":
                raise ProviderError(f"Bedrock request timed out ({code})") from exc
            raise ProviderError(f"Bedrock Converse failed ({code})") from exc
        except exceptions.BotoCoreError as exc:
            raise ProviderError(f"Bedrock client failed ({type(exc).__name__})") from exc
        return _parse_bedrock_reply(response, self.model_id, (perf_counter() - start) * 1000)


def _parse_bedrock_reply(response: dict, model_id: str, latency_ms: float) -> ChatResult:
    try:
        message = response["output"]["message"]
        if message["role"] != "assistant" or not isinstance(message["content"], list):
            raise ValueError("invalid assistant message")
        parts = [block["text"] for block in message["content"] if "text" in block]
        if not parts:
            raise ValueError("missing text")
        text = "".join(parts)
        tokens = response.get("usage") or {}
        metrics = response.get("metrics") or {}
        duration_ms = _optional_count(metrics, "latencyMs")
        usage = ChatUsage(
            prompt_tokens=_optional_count(tokens, "inputTokens"),
            output_tokens=_optional_count(tokens, "outputTokens"),
            server_duration_ns=duration_ms * 1_000_000 if duration_ms is not None else None,
        )
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ProviderError("Bedrock returned an invalid or non-text chat reply") from exc
    return ChatResult(text, model_id, usage if usage != ChatUsage() else None, latency_ms)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a text chat provider smoke test.")
    parser.add_argument("provider", nargs="?", default="mock", choices=("mock", "ollama", "bedrock"))
    parser.add_argument("--prompt", default="Reply with the single word READY.")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--model", help="Ollama model or Bedrock model/inference profile ID")
    parser.add_argument("--region", help="AWS region for Bedrock")
    parser.add_argument("--profile", help="Optional AWS credential profile for Bedrock")
    parser.add_argument("--connect-timeout", type=float, default=5.0, help="Bedrock connect timeout in seconds")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--max-output-tokens", type=int, default=DEFAULT_MAX_OUTPUT_TOKENS)
    args = parser.parse_args()

    provider: ChatProvider
    try:
        if args.provider == "mock":
            provider = MockProvider()
        elif args.provider == "ollama":
            provider = OllamaProvider(args.url, args.model or DEFAULT_MODEL, args.timeout, args.max_output_tokens)
        else:
            provider = BedrockProvider(
                args.model or "",
                region=args.region,
                profile=args.profile,
                connect_timeout=args.connect_timeout,
                read_timeout=args.timeout,
                max_output_tokens=args.max_output_tokens,
            )
        result = provider.chat([{"role": "user", "content": args.prompt}])
    except (ProviderError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps({**asdict(result), "latency_ms": round(result.latency_ms, 3)}))


if __name__ == "__main__":
    main()
