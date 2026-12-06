"""EVE blueprint rule (plans/eve-visual-engine, conflict C2): feature code never
touches an AI SDK client. Model calls go through provider_service
(complete_text, stream_completion, generate_image, moderate).

Importing the SDK only to catch its exception types (e.g. `_openai.RateLimitError`)
is allowed; constructing or fetching a client is not."""
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
ALLOWED = {APP / "services" / "provider_service.py"}
FORBIDDEN = re.compile(
    r"_get_openai\s*\(|_get_anthropic\s*\(|\bAsync(OpenAI|Anthropic)\s*\(|\b(openai|anthropic)\.(OpenAI|Anthropic)\s*\("
)


def test_no_feature_module_builds_or_fetches_an_sdk_client():
    offenders = []
    for path in APP.rglob("*.py"):
        if path in ALLOWED:
            continue
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if FORBIDDEN.search(line):
                offenders.append(f"{path.relative_to(APP.parent)}:{n}: {line.strip()}")
    assert not offenders, "Use provider_service instead:\n" + "\n".join(offenders)
