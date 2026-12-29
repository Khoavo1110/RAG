import pytest


def test_budget_counts_attempts_and_rejects_one_more():
    from backend.app.agents.budget import RunBudget, BudgetExceeded
    budget = RunBudget(max_model_calls=2)
    budget.consume_model_call()
    budget.consume_model_call()
    with pytest.raises(BudgetExceeded):
        budget.consume_model_call()
    assert budget.model_calls == 2


def test_budget_deadline_uses_monotonic_clock():
    from backend.app.agents.budget import RunBudget, BudgetExceeded
    now = [10.0]
    budget = RunBudget(timeout=3, clock=lambda: now[0])
    now[0] = 14.0
    with pytest.raises(BudgetExceeded):
        budget.consume_model_call()


def test_budget_context_is_request_local():
    import asyncio
    from backend.app.agents.budget import RunBudget, current_budget

    async def call(count):
        budget = RunBudget()
        token = current_budget.set(budget)
        try:
            await asyncio.sleep(0)
            for _ in range(count):
                current_budget.get().consume_model_call()
            return budget.model_calls
        finally:
            current_budget.reset(token)

    async def run():
        return await asyncio.gather(call(1), call(2))

    assert asyncio.run(run()) == [1, 2]
    assert current_budget.get() is None
