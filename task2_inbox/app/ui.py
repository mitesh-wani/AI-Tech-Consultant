# Why: serves plain HTML/CSS/JS pages for the Task 2 inbox review UI (/) and rules/autosend
# dashboard (/rules) without any frontend framework.

BASE_CSS = """
* { box-sizing: border-box; }
body { font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 16px; background: #f8fafc; color: #0f172a; line-height: 1.5; }
.wrap { max-width: 820px; margin: 0 auto; }
nav { display: flex; gap: 16px; margin-bottom: 16px; padding-bottom: 10px; border-bottom: 1px solid #cbd5e1; align-items: center; }
nav a { text-decoration: none; color: #2563eb; font-weight: 600; }
h1 { font-size: 1.35rem; margin: 0 0 12px; }
h2 { font-size: 1.1rem; margin: 18px 0 8px; }
button { padding: 8px 14px; border: 0; border-radius: 8px; background: #2563eb; color: #fff; font-size: 0.95rem; font-weight: 600; cursor: pointer; }
button.sec { background: #475569; }
button.warn { background: #d97706; }
button:disabled { opacity: 0.6; cursor: wait; }
.card { background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px; margin-bottom: 10px; }
.email-row { cursor: pointer; display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.email-row:hover { border-color: #94a3b8; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 0.8rem; font-weight: 600; background: #e2e8f0; color: #1e293b; }
.badge.wait { background: #fef3c7; color: #92400e; }
.badge.auto { background: #dcfce7; color: #166534; }
.badge.done { background: #dbeafe; color: #1e40af; }
.pre { white-space: pre-wrap; margin: 6px 0; }
textarea { width: 100%; padding: 10px; border: 1px solid #cbd5e1; border-radius: 8px; font-size: 0.95rem; margin: 8px 0; }
.actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
.learned { background: #ecfeff; border: 1px solid #06b6d4; color: #155e75; padding: 10px; border-radius: 8px; margin-top: 10px; }
table { width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #e2e8f0; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 0.9rem; }
"""

INBOX_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Inbox Triage</title>
  <style>{BASE_CSS}</style>
</head>
<body>
  <div class="wrap">
    <nav>
      <a href="/">Inbox</a>
      <a href="/rules">Rules &amp; Auto-send</a>
      <button id="load-btn" style="margin-left:auto">Load sample emails</button>
    </nav>
    <h1>Customer Inbox</h1>
    <div id="detail"></div>
    <div id="list">Loading...</div>
  </div>
  <script>
    const listEl = document.getElementById("list");
    const detailEl = document.getElementById("detail");
    const loadBtn = document.getElementById("load-btn");

    loadBtn.addEventListener("click", async () => {{
      loadBtn.disabled = true;
      loadBtn.textContent = "Loading 5...";
      try {{
        await fetch("/emails/load-sample", {{method: "POST"}});
        await loadEmails();
      }} finally {{
        loadBtn.disabled = false;
        loadBtn.textContent = "Load sample emails";
      }}
    }});

    async function loadEmails() {{
      const res = await fetch("/emails");
      const rows = await res.json();
      listEl.innerHTML = "";
      if (!rows.length) {{
        listEl.innerHTML = '<div class="card">No emails yet. Click "Load sample emails".</div>';
        return;
      }}
      for (const e of rows) {{
        const card = document.createElement("div");
        card.className = "card email-row";
        const left = document.createElement("div");
        left.innerHTML = `<strong></strong> <span class="badge">${{e.category}}</span> <span class="badge">U${{e.urgency}}</span>`;
        left.querySelector("strong").textContent = e.subject;

        const badge = document.createElement("span");
        if (e.draft_status === "auto_sent") {{
          badge.className = "badge auto";
          badge.textContent = "Auto-sent";
        }} else if (!e.has_action) {{
          badge.className = "badge wait";
          badge.textContent = "waiting for reply";
        }} else {{
          badge.className = "badge done";
          badge.textContent = "replied";
        }}

        card.appendChild(left);
        card.appendChild(badge);
        card.addEventListener("click", () => openEmail(e.id));
        listEl.appendChild(card);
      }}
    }}

    async function openEmail(id) {{
      const res = await fetch(`/emails/${{encodeURIComponent(id)}}`);
      const data = await res.json();
      detailEl.innerHTML = "";
      const card = document.createElement("div");
      card.className = "card";

      const title = document.createElement("h2");
      title.textContent = data.subject;
      const meta = document.createElement("div");
      meta.textContent = `From: ${{data.from}} | Category: ${{data.category}}/${{data.intent}} | Risk: ${{data.risk}}`;
      const body = document.createElement("p");
      body.className = "pre";
      body.textContent = data.body;

      card.appendChild(title);
      card.appendChild(meta);
      card.appendChild(body);

      if (data.draft) {{
        const dHead = document.createElement("h2");
        dHead.textContent = `Draft (${{data.draft.status}}, escalate=${{data.draft.escalate}})`;
        const dBody = document.createElement("p");
        dBody.className = "pre";
        dBody.textContent = data.draft.body;
        card.appendChild(dHead);
        card.appendChild(dBody);

        if (data.draft.kb_sources && data.draft.kb_sources.length) {{
          const ul = document.createElement("ul");
          for (const url of data.draft.kb_sources) {{
            const li = document.createElement("li");
            const a = document.createElement("a");
            a.href = url;
            a.target = "_blank";
            a.rel = "noopener";
            a.textContent = url;
            li.appendChild(a);
            ul.appendChild(li);
          }}
          card.appendChild(ul);
        }}

        const box = document.createElement("textarea");
        box.rows = 4;
        box.value = data.draft.body;
        card.appendChild(box);

        const acts = document.createElement("div");
        acts.className = "actions";
        const b1 = document.createElement("button");
        b1.textContent = "Send as is";
        const b2 = document.createElement("button");
        b2.className = "warn";
        b2.textContent = "Edit and send";
        const b3 = document.createElement("button");
        b3.className = "sec";
        b3.textContent = "Write own";

        const feedback = document.createElement("div");
        async function sendAction(kind, text) {{
          b1.disabled = b2.disabled = b3.disabled = true;
          const r = await fetch(`/emails/${{encodeURIComponent(id)}}/action`, {{
            method: "POST",
            headers: {{"Content-Type": "application/json"}},
            body: JSON.stringify({{kind, final_text: text}})
          }});
          const out = await r.json();
          feedback.className = "learned";
          feedback.textContent = out.learned_rule
            ? `Learned rule (v${{out.rules_version}}): ${{out.learned_rule}}`
            : "Learned: no change";
          await loadEmails();
          b1.disabled = b2.disabled = b3.disabled = false;
        }}

        b1.addEventListener("click", () => sendAction("send_as_is", data.draft.body));
        b2.addEventListener("click", () => sendAction("edited", box.value));
        b3.addEventListener("click", () => {{
          if (box.value === data.draft.body) {{
            box.value = "";
            box.placeholder = "Write your own reply, then click Write own again...";
            return;
          }}
          sendAction("wrote_own", box.value);
        }});

        acts.appendChild(b1);
        acts.appendChild(b2);
        acts.appendChild(b3);
        card.appendChild(acts);
        card.appendChild(feedback);
      }}
      detailEl.appendChild(card);
    }}

    loadEmails();
  </script>
</body>
</html>
"""

RULES_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Rules &amp; Auto-send</title>
  <style>{BASE_CSS}</style>
</head>
<body>
  <div class="wrap">
    <nav><a href="/">Inbox</a><a href="/rules">Rules &amp; Auto-send</a></nav>
    <h1>Rules &amp; Auto-send</h1>
    <div class="card">
      <strong>Rules Version:</strong> <span id="ver">0</span>
      <input id="rb-ver" type="number" min="0" style="width:80px;margin-left:12px;padding:4px" />
      <button id="rb-btn" class="sec">Rollback</button>
    </div>
    <h2>Active Rules</h2>
    <div id="rules-list">Loading...</div>
    <h2>Auto-send Status</h2>
    <div id="state-list">Loading...</div>
    <h2>Auto-send Log</h2>
    <div id="log-list">Loading...</div>
  </div>
  <script>
    async function loadRules() {{
      const res = await fetch("/rules-data");
      const data = await res.json();
      document.getElementById("ver").textContent = data.rules_version;

      const rEl = document.getElementById("rules-list");
      rEl.innerHTML = data.rules.length ? "" : '<div class="card">No active rules.</div>';
      for (const r of data.rules) {{
        const c = document.createElement("div");
        c.className = "card";
        c.textContent = `[${{r.kind_key}}] (confidence=${{r.confidence_count}}, v${{r.rules_version}}) ${{r.rule}}`;
        rEl.appendChild(c);
      }}

      const sEl = document.getElementById("state-list");
      if (!data.autosend_state.length) {{
        sEl.innerHTML = '<div class="card">No auto-send state yet.</div>';
      }} else {{
        const tbl = document.createElement("table");
        tbl.innerHTML = "<tr><th>kind_key</th><th>auto_send</th><th>consecutive</th></tr>";
        for (const s of data.autosend_state) {{
          const tr = document.createElement("tr");
          tr.innerHTML = `<td>${{s.kind_key}}</td><td>${{s.auto_send ? "ON" : "OFF"}}</td><td>${{s.consecutive_unchanged}}</td>`;
          tbl.appendChild(tr);
        }}
        sEl.innerHTML = "";
        sEl.appendChild(tbl);
      }}

      const lEl = document.getElementById("log-list");
      lEl.innerHTML = data.autosend_log.length ? "" : '<div class="card">No log entries yet.</div>';
      for (const l of data.autosend_log) {{
        const c = document.createElement("div");
        c.className = "card";
        c.textContent = `${{l.ts}} | ${{l.kind_key}} | ${{l.event}} | ${{l.reason}}`;
        lEl.appendChild(c);
      }}
    }}

    document.getElementById("rb-btn").addEventListener("click", async () => {{
      const v = Number(document.getElementById("rb-ver").value || 0);
      await fetch("/rules/rollback", {{
        method: "POST",
        headers: {{"Content-Type": "application/json"}},
        body: JSON.stringify({{version: v}})
      }});
      await loadRules();
    }});

    loadRules();
  </script>
</body>
</html>
"""
