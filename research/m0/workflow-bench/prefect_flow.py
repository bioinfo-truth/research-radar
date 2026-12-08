from prefect import flow

from lab import execute_job


@flow(name="rr-synthetic-flow", retries=4, retry_delay_seconds=1)
def collect_pages(run: str) -> str:
    return execute_job(run)
