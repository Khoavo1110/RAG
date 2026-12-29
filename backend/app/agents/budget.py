"""Request-scoped execution limits; no prompts or provider secrets are stored."""
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic
from typing import Callable


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class RunBudget:
    max_model_calls: int = 8
    timeout: float = 240
    clock: Callable[[], float] = field(default=monotonic, repr=False)
    model_calls: int = 0
    started: float = field(init=False)

    def __post_init__(self):
        self.started = self.clock()

    def remaining(self) -> float:
        return max(0.0, self.timeout - (self.clock() - self.started))

    def check(self):
        if self.remaining() <= 0:
            raise BudgetExceeded('deadline')

    def consume_model_call(self):
        self.check()
        if self.model_calls >= self.max_model_calls:
            raise BudgetExceeded('model_call_limit')
        self.model_calls += 1


current_budget: ContextVar[RunBudget | None] = ContextVar('nori_run_budget', default=None)
