import unittest
from unittest.mock import patch

from botocore import exceptions

from xentinelops_llm import BedrockProvider, ChatUsage, ProviderError


class BedrockProviderTest(unittest.TestCase):
    def setUp(self):
        self.session = self.enterContext(patch("boto3.Session"))
        self.client = self.session.return_value.client.return_value
        self.provider = BedrockProvider(
            "test.inference-profile",
            region="us-east-1",
            profile="demo",
            connect_timeout=3,
            read_timeout=20,
            max_output_tokens=16,
        )
        self.messages = [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Say READY."},
            {"role": "assistant", "content": "OK."},
            {"role": "user", "content": "Proceed."},
        ]

    def test_request_and_reply(self):
        self.client.converse.return_value = {
            "output": {"message": {
                "role": "assistant",
                "content": [{"text": "RE"}, {"reasoningContent": {}}, {"text": "ADY"}],
            }},
            "usage": {"inputTokens": 13, "outputTokens": 2},
            "metrics": {"latencyMs": 21},
        }

        result = self.provider.chat(self.messages)

        self.session.assert_called_once_with(profile_name="demo", region_name="us-east-1")
        args, kwargs = self.session.return_value.client.call_args
        self.assertEqual(args, ("bedrock-runtime",))
        config = kwargs["config"]
        self.assertEqual((config.connect_timeout, config.read_timeout), (3, 20))
        self.assertEqual(config.retries["total_max_attempts"], 1)
        self.client.converse.assert_called_once_with(
            modelId="test.inference-profile",
            system=[{"text": "Be brief."}],
            messages=[
                {"role": "user", "content": [{"text": "Say READY."}]},
                {"role": "assistant", "content": [{"text": "OK."}]},
                {"role": "user", "content": [{"text": "Proceed."}]},
            ],
            inferenceConfig={"maxTokens": 16},
        )
        self.assertEqual(result.text, "READY")
        self.assertEqual(result.model, "test.inference-profile")
        self.assertEqual(result.usage, ChatUsage(13, 2, 21_000_000))
        self.assertGreaterEqual(result.latency_ms, 0)

    def test_optional_metrics(self):
        self.client.converse.return_value = {
            "output": {"message": {"role": "assistant", "content": [{"text": "READY"}]}},
        }
        self.assertIsNone(self.provider.chat(self.messages[1:]).usage)
        self.assertNotIn("system", self.client.converse.call_args.kwargs)

    def test_invalid_reply(self):
        self.client.converse.return_value = {"output": {}}
        with self.assertRaisesRegex(ProviderError, "invalid or non-text"):
            self.provider.chat(self.messages)

    def test_service_errors(self):
        for code, message in (
            ("AccessDeniedException", "access denied"),
            ("ThrottlingException", "throttled"),
            ("ExpiredTokenException", "credentials rejected"),
            ("ModelTimeoutException", "timed out"),
        ):
            with self.subTest(code=code):
                self.client.converse.side_effect = exceptions.ClientError({"Error": {"Code": code}}, "Converse")
                with self.assertRaisesRegex(ProviderError, message):
                    self.provider.chat(self.messages)

    def test_missing_credentials(self):
        self.client.converse.side_effect = exceptions.NoCredentialsError()
        with self.assertRaisesRegex(ProviderError, "credentials unavailable"):
            self.provider.chat(self.messages)

    def test_missing_profile(self):
        self.session.side_effect = exceptions.ProfileNotFound(profile="demo")
        with self.assertRaisesRegex(ProviderError, "credentials unavailable"):
            self.provider.chat(self.messages)
        self.client.converse.assert_not_called()

    def test_read_timeout(self):
        self.client.converse.side_effect = exceptions.ReadTimeoutError(endpoint_url="https://example.invalid")
        with self.assertRaisesRegex(ProviderError, "timed out"):
            self.provider.chat(self.messages)
