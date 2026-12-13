# Why: serves minimal, mobile-friendly HTML/JS pages for the chat UI (/) and expert loop (/experts)
# without any frontend build step or framework.

BASE_CSS = """
* { box-sizing: border-box; }
body { font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 16px; background: #f8fafc; color: #0f172a; line-height: 1.5; }
.wrap { max-width: 720px; margin: 0 auto; }
nav { display: flex; gap: 16px; margin-bottom: 16px; padding-bottom: 10px; border-bottom: 1px solid #cbd5e1; }
nav a { text-decoration: none; color: #2563eb; font-weight: 600; }
h1 { font-size: 1.35rem; margin: 0 0 12px; }
h2 { font-size: 1.1rem; margin: 20px 0 8px; }
form { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; }
input[type=text], textarea { flex: 1; min-width: 200px; padding: 10px 12px; border: 1px solid #cbd5e1; border-radius: 8px; font-size: 1rem; background: #fff; }
button { padding: 10px 16px; border: 0; border-radius: 8px; background: #2563eb; color: #fff; font-size: 1rem; font-weight: 600; cursor: pointer; }
button:disabled { opacity: 0.6; cursor: wait; }
.card { background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px; margin-bottom: 12px; }
.banner { background: #fef3c7; border: 1px solid #f59e0b; color: #92400e; padding: 10px 12px; border-radius: 8px; margin-bottom: 12px; font-weight: 600; }
.answer { white-space: pre-wrap; margin: 0 0 12px; }
.meta { font-size: 0.85rem; color: #475569; margin-top: 10px; }
.sources { margin: 8px 0; padding-left: 18px; }
.images { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-top: 10px; }
.thumb { border: 1px solid #e2e8f0; border-radius: 8px; padding: 8px; background: #f8fafc; }
.thumb img { width: 100%; height: auto; border-radius: 4px; display: block; margin-bottom: 6px; }
.thumb p { margin: 0; font-size: 0.85rem; color: #334155; }
"""

CHAT_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Knowledge Brain Chat</title>
  <style>{BASE_CSS}</style>
</head>
<body>
  <div class="wrap">
    <nav><a href="/">Chat</a><a href="/experts">Experts</a></nav>
    <h1>AI Tech Consultant</h1>
    <form id="ask-form">
      <input id="q" type="text" maxlength="500" placeholder="Ask a Brilliant Directories question..." required />
      <button id="btn" type="submit">Ask</button>
    </form>
    <div id="result"></div>
  </div>
  <script>
    const form = document.getElementById("ask-form");
    const qInput = document.getElementById("q");
    const btn = document.getElementById("btn");
    const resultEl = document.getElementById("result");

    form.addEventListener("submit", async (e) => {{
      e.preventDefault();
      const question = qInput.value.trim();
      if (!question) return;
      btn.disabled = true;
      resultEl.innerHTML = '<div class="card">Thinking...</div>';
      try {{
        const res = await fetch("/ask", {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify({{question}})
        }});
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Request failed");
        renderAnswer(data);
      }} catch (err) {{
        resultEl.innerHTML = "";
        const card = document.createElement("div");
        card.className = "card";
        card.textContent = "Error: " + err.message;
        resultEl.appendChild(card);
      }} finally {{
        btn.disabled = false;
      }}
    }});

    function renderAnswer(data) {{
      resultEl.innerHTML = "";
      if (!data.can_answer) {{
        const banner = document.createElement("div");
        banner.className = "banner";
        const taskNote = data.expert_task_id ? ` (Task #${{data.expert_task_id}})` : "";
        banner.textContent = "I don't know, a human expert has been notified" + taskNote;
        resultEl.appendChild(banner);
      }}

      const card = document.createElement("div");
      card.className = "card";

      const ans = document.createElement("p");
      ans.className = "answer";
      ans.textContent = data.answer;
      card.appendChild(ans);

      if (data.citations && data.citations.length) {{
        const ul = document.createElement("ul");
        ul.className = "sources";
        for (const c of data.citations) {{
          const li = document.createElement("li");
          if (c.page_url.startsWith("http")) {{
            const a = document.createElement("a");
            a.href = c.page_url;
            a.target = "_blank";
            a.rel = "noopener";
            a.textContent = c.title || c.page_url;
            li.appendChild(a);
          }} else {{
            li.textContent = c.title || c.page_url;
          }}
          ul.appendChild(li);
        }}
        card.appendChild(ul);
      }}

      if (data.images && data.images.length) {{
        const grid = document.createElement("div");
        grid.className = "images";
        for (const img of data.images) {{
          const box = document.createElement("div");
          box.className = "thumb";
          const imageEl = document.createElement("img");
          imageEl.src = img.image_url;
          imageEl.alt = img.caption;
          const cap = document.createElement("p");
          cap.textContent = img.caption;
          box.appendChild(imageEl);
          box.appendChild(cap);
          grid.appendChild(box);
        }}
        card.appendChild(grid);
      }}

      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = `Cost: $${{Number(data.cost_usd).toFixed(6)}} | Time: ${{Math.round(data.latency_ms)}} ms`;
      card.appendChild(meta);
      resultEl.appendChild(card);
    }}
  </script>
</body>
</html>
"""

EXPERTS_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Expert Tasks</title>
  <style>{BASE_CSS}</style>
</head>
<body>
  <div class="wrap">
    <nav><a href="/">Chat</a><a href="/experts">Experts</a></nav>
    <h1>Expert Tasks</h1>
    <h2>Open Tasks</h2>
    <div id="open-list">Loading...</div>
    <h2>Answered Tasks</h2>
    <div id="answered-list">Loading...</div>
  </div>
  <script>
    async function loadTasks() {{
      const res = await fetch("/expert-tasks?status=all");
      const tasks = await res.json();
      const openEl = document.getElementById("open-list");
      const ansEl = document.getElementById("answered-list");
      openEl.innerHTML = "";
      ansEl.innerHTML = "";

      const openTasks = tasks.filter(t => t.status === "open");
      const ansTasks = tasks.filter(t => t.status !== "open");

      if (!openTasks.length) openEl.innerHTML = '<div class="card">No open tasks.</div>';
      for (const t of openTasks) {{
        const card = document.createElement("div");
        card.className = "card";
        const q = document.createElement("p");
        q.innerHTML = `<strong>#${{t.id}}</strong> `;
        q.appendChild(document.createTextNode(t.question));
        card.appendChild(q);

        const row = document.createElement("form");
        const input = document.createElement("textarea");
        input.rows = 2;
        input.placeholder = "Type expert answer...";
        input.required = true;
        const send = document.createElement("button");
        send.type = "submit";
        send.textContent = "Send";
        row.appendChild(input);
        row.appendChild(send);

        row.addEventListener("submit", async (e) => {{
          e.preventDefault();
          send.disabled = true;
          await fetch(`/expert-tasks/${{t.id}}/answer`, {{
            method: "POST",
            headers: {{"Content-Type": "application/json"}},
            body: JSON.stringify({{answer: input.value.trim()}})
          }});
          await loadTasks();
        }});
        card.appendChild(row);
        openEl.appendChild(card);
      }}

      if (!ansTasks.length) ansEl.innerHTML = '<div class="card">No answered tasks yet.</div>';
      for (const t of ansTasks) {{
        const card = document.createElement("div");
        card.className = "card";
        const q = document.createElement("p");
        q.innerHTML = `<strong>#${{t.id}}</strong> `;
        q.appendChild(document.createTextNode(t.question));
        const a = document.createElement("p");
        a.className = "answer";
        a.textContent = t.answer || "";
        card.appendChild(q);
        card.appendChild(a);
        ansEl.appendChild(card);
      }}
    }}
    loadTasks();
  </script>
</body>
</html>
"""
