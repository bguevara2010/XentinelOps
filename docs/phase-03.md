# Phase 03 chat providers

`ChatProvider.chat(messages)` accepts an ordered sequence of text messages with a role and content. It returns `ChatResult` with the reply text, the provider's model identifier, client latency in milliseconds, and optional usage. `MockProvider` returns `READY` and model `mock` without a network request or token counts. `OllamaProvider` sends a non-streaming `POST /api/chat`, forwards the output limit as `options.num_predict`, and reports prompt tokens, output tokens, and server duration when Ollama supplies them. Connection failures, timeouts, HTTP errors, and invalid replies raise `ProviderError`. See the [Ollama chat API](https://docs.ollama.com/api/chat) for the response fields.

## Run the smoke checks

From the repository root, run `make bootstrap` if `.venv` is missing. Mock and Ollama use the Python standard library. The command selects the mock when no provider is specified.

```bash
.venv/bin/python -m xentinelops_llm mock
.venv/bin/python -m xentinelops_llm ollama \\
  --url http://127.0.0.1:11434 --model qwen2.5:1.5b \\
  --timeout 60 --max-output-tokens 16
```

The mock runs without a server. For the Ollama check, start `ollama serve` in another terminal if the server is stopped. Run `ollama pull qwen2.5:1.5b` if the model is missing. The command defaults to the URL and model shown above, a 60-second socket timeout, and a 128-token output limit. Use `--prompt` to change the default prompt, which asks for the single word `READY`. The same settings are available as `OllamaProvider` constructor arguments.

## Provider selection and request limits

The CLI uses `MockProvider` when the provider argument is omitted. Pass `ollama` or `bedrock` explicitly to send a request to that provider. Backend options alone leave the mock selected.

| Provider | Timeout scope | Output token scope |
| --- | --- | --- |
| Mock | Runs in-process without a socket timeout. | Returns fixed text without model generation. |
| Ollama | `--timeout` defaults to 60 seconds and is passed to `urlopen` as the socket timeout for blocking operations. | `--max-output-tokens` is sent as `options.num_predict` for each chat request. |
| Bedrock | `--connect-timeout` defaults to 5 seconds and controls the SDK connection timeout. `--timeout` defaults to 60 seconds and controls the SDK read timeout. The SDK is configured for one Converse attempt. | `--max-output-tokens` is sent as `inferenceConfig.maxTokens` for each Converse request. |

The socket timeouts apply to their respective network operations. The client imposes no overall wall-clock deadline across credential resolution, connection setup, and response processing. Both inference providers default to 128 output tokens per request. The cap does not include prompt tokens. The caller supplies the message history for each request. The CLI and providers keep no cumulative token, time, or spend budget across calls or sessions.

## Observed results

| Provider | Reply | Model reported | Python latency | Prompt tokens | Output tokens |
| --- | --- | --- | --- | --- | --- |
| Mock | `READY` | `mock` | 0.053 ms | — | — |
| Local Ollama | `READY` | `qwen2.5:1.5b` | 9,908.788 ms | 36 | 2 |

The real request used the default local endpoint and a 16-token output limit. Ollama reported `total_duration` of 9,787,516,386 ns. The recorded CLI latency measured elapsed time around the provider call. The current providers report their own client latency and the deterministic mock reports zero. An additional offline mock check blocked network access, and a loopback test server verified the request payload, missing usage, timeout, refused connection, HTTP error, and malformed or incomplete responses.

## Amazon Bedrock Converse

Install the optional SDK in the project environment and run the offline tests.

```bash
.venv/bin/python -m pip install -r requirements-bedrock.txt
.venv/bin/python -m unittest discover -s tests -v
```

To run a live check when authorized, set `BEDROCK_MODEL_ID` to a Converse-compatible model ID or inference profile ID or ARN, and set `BEDROCK_REGION` to its AWS region.

```bash
.venv/bin/python -m xentinelops_llm bedrock \\
  --region "${BEDROCK_REGION:?Set the AWS region}" \\
  --model "${BEDROCK_MODEL_ID:?Set the model or inference profile}" \\
  --connect-timeout 5 --timeout 60 --max-output-tokens 16
```

Boto3 resolves credentials through its AWS credential chain. Add `--profile PROFILE_NAME` to select a named AWS profile. If `--region` is omitted, Boto3 resolves the region from its environment and configuration. The default connect and read timeouts are 5 and 60 seconds, respectively. The default output limit is 128 tokens. The SDK sends one request attempt, so access denial and throttling surface as provider errors.

Converse takes leading system messages in its separate `system` field and preserves the order of user and assistant messages. The result uses the requested model or inference profile identifier. It includes client elapsed time, reported input and output tokens, and server latency converted from `metrics.latencyMs` to nanoseconds when available. Client latency includes SDK initialization on the first call. See the [Boto3 Converse reference](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-runtime/client/converse.html).

Seven tests passed with a simulated Boto3 session and client. They cover request mapping, reply text and usage, missing metrics, invalid replies, missing and rejected credentials, access denial, throttling, and timeouts. These tests ran without contacting AWS.

### Live Bedrock smoke test

A single Converse request used the SSO role selected by the `xentinelops-personal` profile in `us-east-1`, the default prompt (`Reply with the single word READY.`), and a 32-token output limit.

```bash
.venv/bin/python -m xentinelops_llm bedrock --profile xentinelops-personal --region us-east-1 --model amazon.nova-micro-v1:0 --max-output-tokens 32
```

```json
{"text": "READY", "model": "amazon.nova-micro-v1:0", "usage": {"prompt_tokens": 8, "output_tokens": 3, "server_duration_ns": 254000000}, "latency_ms": 1940.021}
```

The smoke test passed because the reply contained text and reported both token counts. Python measured 1,940.021 ms, including SDK initialization and request time. Bedrock reported 254 ms of server latency.

### Account-specific model access

Nova Micro passed with the SSO role. Haiku 5.5 access was reported blocked for this account even though the agreement status showed `AVAILABLE`. The closeout run made no additional AWS calls.

### Closeout checks

```bash
.venv/bin/python -m xentinelops_llm
.venv/bin/python -m unittest discover -s tests -v
make check
```

The default invocation returned `READY` from model `mock`. Offline checks verified that only explicit provider selection activates Ollama or Bedrock, and that the CLI forwards each configured timeout and per-request output limit. All seven simulated Bedrock tests and `make check` passed.
