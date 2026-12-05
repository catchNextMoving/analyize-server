CONTEXT_SCHEMA_VERSION = "chart-search-context-v1"
IMAGE_PRICE_CONTEXT_SCHEMA_VERSION = "chart-search-image-turn-v1"
OBSERVED_PRICE_CONTEXT_SCHEMA_VERSION = "chart-search-observed-slots-v1"


def price_context_schema(context):
    if context.image_price_mask is not None: return OBSERVED_PRICE_CONTEXT_SCHEMA_VERSION  # fmt: skip # noqa: E701
    return (
        IMAGE_PRICE_CONTEXT_SCHEMA_VERSION
        if context.image_price_channels
        else CONTEXT_SCHEMA_VERSION
    )
