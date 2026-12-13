# Why: verifies FastAPI serves the plain HTML chat (/) and expert (/experts) pages.

import httpx

from app.main import app


async def test_ui_pages_served() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        r_chat = await client.get("/")
        r_exp = await client.get("/experts")

    assert r_chat.status_code == 200
    assert "text/html" in r_chat.headers["content-type"]
    assert "AI Tech Consultant" in r_chat.text

    assert r_exp.status_code == 200
    assert "text/html" in r_exp.headers["content-type"]
    assert "Expert Tasks" in r_exp.text
