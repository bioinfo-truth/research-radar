from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy


@workflow.defn
class PilotReady:
    @workflow.run
    async def run(self) -> bool:
        return True


@workflow.defn
class TopicWindow:
    @workflow.run
    async def run(self, request: dict) -> dict:
        if request["mode"] == "scheduled":
            await workflow.sleep(timedelta(seconds=request["timer_seconds"]))
        return await workflow.execute_activity(
            "collect-topic-window",
            request,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=1),
            result_type=dict,
        )
