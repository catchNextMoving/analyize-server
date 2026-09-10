from typing import Literal, TypeAlias

ResultLimit: TypeAlias = Literal[10, 20, 30]


DEFAULT_RESULT_LIMIT: ResultLimit = 20


ALLOWED_RESULT_LIMITS: tuple[ResultLimit, ...] = (10, 20, 30)


CANDIDATE_POOL_MULTIPLIER = 10
