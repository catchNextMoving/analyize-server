# Search Intent Adapters

[Condition and merge policy](../POLICY.md)

Server implementation:

```text
HeuristicSearchIntentResolver
  - default
  - not a general natural-language understanding layer
  - only extracts explicit symbol/interval/market/exclude/weight hints

OpenAISearchIntentResolver
  - used when SEARCH_INTENT_RESOLVER_BACKEND=openai
  - sends prompt_text and current metadata/search_options to OpenAI Responses API
  - validates strict JSON schema output and merges only allowed SearchOption values
```

The feature owns its external adapter; the shared OpenAI connection is in `app/adapters/openai_client.py`. Production selection is assembled in `app/application/bootstrap.py`. Automated tests inject fakes.

[Korean counterpart](../../../../ko/search-engine/search_intent/code/ADAPTERS_ko.md)
