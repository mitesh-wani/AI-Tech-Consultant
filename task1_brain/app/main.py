# Why: exposes the Knowledge Brain HTTP API; currently only health check for service readiness.

from fastapi import FastAPI

app = FastAPI(title="Task 1 - Knowledge Brain")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
