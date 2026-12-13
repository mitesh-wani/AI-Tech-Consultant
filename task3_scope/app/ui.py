# Why: serves plain HTML/CSS/JS pages for the Task 3 scoping workspace (/) and ChangeReport (/changes)
# with green built-in setting highlights, Approve/download gating, and >20% scope-creep alerts.

BASE_CSS = """
* { box-sizing: border-box; }
body { font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 16px; background: #f8fafc; color: #0f172a; line-height: 1.5; }
.wrap { max-width: 920px; margin: 0 auto; }
nav { display: flex; gap: 16px; margin-bottom: 16px; padding-bottom: 10px; border-bottom: 1px solid #cbd5e1; }
nav a { text-decoration: none; color: #2563eb; font-weight: 600; }
h1 { font-size: 1.35rem; margin: 0 0 12px; }
h2 { font-size: 1.1rem; margin: 18px 0 8px; }
.card { background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 14px; margin-bottom: 12px; }
button, .btn { padding: 8px 14px; border: 0; border-radius: 8px; background: #2563eb; color: #fff; font-size: 0.95rem; font-weight: 600; cursor: pointer; text-decoration: none; display: inline-block; }
button.ok { background: #16a34a; }
button.warn { background: #d97706; }
button:disabled { opacity: 0.5; cursor: not-allowed; }
table { width: 100%; border-collapse: collapse; background: #fff; border: 1px solid #e2e8f0; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; font-size: 0.9rem; }
tr.builtin { background: #dcfce7; }
.alert-red { background: #fee2e2; border: 2px solid #dc2626; color: #991b1b; padding: 12px; border-radius: 8px; font-weight: 700; margin-bottom: 14px; }
.sec-unchanged { border-left: 5px solid #3b82f6; background: #eff6ff; }
.sec-changed { border-left: 5px solid #f59e0b; background: #fffbeb; }
.sec-new { border-left: 5px solid #16a34a; background: #f0fdf4; }
.sec-removed { border-left: 5px solid #dc2626; background: #fef2f2; }
pre { white-space: pre-wrap; background: #f1f5f9; padding: 12px; border-radius: 8px; }
"""

SCOPE_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Project Scoping</title>
  <style>{BASE_CSS}</style>
</head>
<body>
  <div class="wrap">
    <nav><a href="/">Scope Workspace</a><a href="/changes">Change Report</a></nav>
    <h1>Project Scoping &amp; Proposal</h1>
    <div class="card">
      <input id="files" type="file" multiple accept=".txt,.md" />
      <button id="upload-btn">Upload &amp; Scope</button>
    </div>
    <div id="workspace">Loading...</div>
  </div>
  <script>
    const ws = document.getElementById("workspace");
    const fileInput = document.getElementById("files");
    const uploadBtn = document.getElementById("upload-btn");

    uploadBtn.addEventListener("click", async () => {{
      if (!fileInput.files.length) return alert("Select at least one transcript file.");
      uploadBtn.disabled = true;
      ws.innerHTML = '<div class="card">Running scoping pipeline...</div>';
      try {{
        const items = [];
        for (const f of fileInput.files) {{
          items.push({{name: f.name, content: await f.text()}});
        }}
        const res = await fetch("/scope/upload", {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify({{files: items}})
        }});
        if (!res.ok) throw new Error("Scoping failed");
        await loadLatest();
      }} finally {{
        uploadBtn.disabled = false;
      }}
    }});

    async function loadLatest() {{
      const res = await fetch("/scopes/latest");
      const data = await res.json();
      if (!data.scope) {{
        ws.innerHTML = '<div class="card">No scopes yet. Upload transcript(s) above.</div>';
        return;
      }}
      const s = data.scope;
      const checks = Object.fromEntries((data.config_checks || []).map(c => [c.requirement_id, c]));
      const tasksByReq = {{}};
      for (const t of s.tasks) {{
        (tasksByReq[t.requirement_id] = tasksByReq[t.requirement_id] || []).push(t);
      }}

      ws.innerHTML = "";
      const hdr = document.createElement("div");
      hdr.className = "card";
      hdr.innerHTML = `<strong>Scope v${{s.version}}</strong> — Status: <strong>${{s.status}}</strong> | Total: ${{s.total_hours_low}}–${{s.total_hours_high}}h `;

      const appBtn = document.createElement("button");
      appBtn.className = "ok";
      appBtn.textContent = "Approve";
      appBtn.disabled = s.status === "approved";
      appBtn.addEventListener("click", async () => {{
        await fetch(`/scopes/${{s.version}}/approve`, {{method: "POST"}});
        await loadLatest();
      }});

      const dlLink = document.createElement("a");
      dlLink.className = "btn";
      dlLink.style.marginLeft = "8px";
      dlLink.textContent = s.status === "approved" ? "Download proposal.md" : "Download (Approve first)";
      if (s.status === "approved") {{
        dlLink.href = `/scopes/${{s.version}}/proposal.md`;
        dlLink.download = `proposal_v${{s.version}}.md`;
      }} else {{
        dlLink.style.opacity = "0.5";
        dlLink.style.pointerEvents = "none";
      }}
      hdr.appendChild(appBtn);
      hdr.appendChild(dlLink);
      ws.appendChild(hdr);

      const tblCard = document.createElement("div");
      tblCard.className = "card";
      tblCard.innerHTML = "<h2>Scope Table</h2>";
      const tbl = document.createElement("table");
      tbl.innerHTML = "<tr><th>ID</th><th>Requirement</th><th>Existing Setting</th><th>Hours</th></tr>";
      for (const r of s.requirements) {{
        const c = checks[r.id];
        const ts = tasksByReq[r.id] || [];
        const low = ts.reduce((a, b) => a + b.hours_low, 0);
        const high = ts.reduce((a, b) => a + b.hours_high, 0);
        const tr = document.createElement("tr");
        if (c && c.can_use_existing_setting) tr.className = "builtin";
        const srcHtml = (c && c.kb_source_url)
          ? `<a href="${{c.kb_source_url}}" target="_blank" rel="noopener">${{c.setting_name || "Source"}}</a>`
          : (c && c.can_use_existing_setting ? c.setting_name : "Custom");
        tr.innerHTML = `<td>${{r.id}}</td><td></td><td>${{srcHtml}}</td><td>${{low}}–${{high}}h</td>`;
        tr.children[1].textContent = r.text;
        tbl.appendChild(tr);
      }}
      tblCard.appendChild(tbl);
      ws.appendChild(tblCard);

      if (data.questions && data.questions.length) {{
        const qCard = document.createElement("div");
        qCard.className = "card";
        qCard.innerHTML = "<h2>Clarifying Questions</h2>";
        const ul = document.createElement("ul");
        for (const q of data.questions) {{
          const li = document.createElement("li");
          li.textContent = `${{q.text}} (${{q.why}})`;
          ul.appendChild(li);
        }}
        qCard.appendChild(ul);
        ws.appendChild(qCard);
      }}

      if (data.review_flags && data.review_flags.length) {{
        const rCard = document.createElement("div");
        rCard.className = "card";
        rCard.innerHTML = "<h2>Review Notes</h2>";
        const ul = document.createElement("ul");
        for (const f of data.review_flags) {{
          const li = document.createElement("li");
          li.textContent = f;
          ul.appendChild(li);
        }}
        rCard.appendChild(ul);
        ws.appendChild(rCard);
      }}

      const chCard = document.createElement("div");
      chCard.className = "card";
      chCard.innerHTML = "<h2>Request Changes (Follow-up Transcript)</h2>";
      const chFile = document.createElement("input");
      chFile.type = "file";
      chFile.accept = ".txt,.md";
      const chBtn = document.createElement("button");
      chBtn.className = "warn";
      chBtn.textContent = "Request changes";
      chBtn.addEventListener("click", async () => {{
        if (!chFile.files.length) return alert("Select a follow-up transcript file.");
        chBtn.disabled = true;
        const text = await chFile.files[0].text();
        await fetch(`/scopes/${{s.version}}/diff`, {{
          method: "POST",
          headers: {{"Content-Type": "application/json"}},
          body: JSON.stringify({{transcript: text}})
        }});
        window.location.href = "/changes";
      }});
      chCard.appendChild(chFile);
      chCard.appendChild(chBtn);
      ws.appendChild(chCard);

      const pCard = document.createElement("div");
      pCard.className = "card";
      pCard.innerHTML = "<h2>Proposal Preview</h2>";
      const pre = document.createElement("pre");
      pre.textContent = data.proposal_md || "";
      pCard.appendChild(pre);
      ws.appendChild(pCard);
    }}

    loadLatest();
  </script>
</body>
</html>
"""

CHANGES_HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Change Report</title>
  <style>{BASE_CSS}</style>
</head>
<body>
  <div class="wrap">
    <nav><a href="/">Scope Workspace</a><a href="/changes">Change Report</a></nav>
    <h1>Scope Change Report</h1>
    <div id="report">Loading...</div>
  </div>
  <script>
    async function loadReport() {{
      const res = await fetch("/changes/latest");
      const r = await res.json();
      const el = document.getElementById("report");
      if (!r.from_version) {{
        el.innerHTML = '<div class="card">No change report yet.</div>';
        return;
      }}
      el.innerHTML = "";
      if (r.quote_separately_alert) {{
        const alert = document.createElement("div");
        alert.className = "alert-red";
        alert.textContent = `quote this separately (extra hours beyond v${{r.from_version}}: ${{r.extra_hours_pct}}%)`;
        el.appendChild(alert);
      }}

      function addSection(title, cls, items) {{
        const card = document.createElement("div");
        card.className = "card " + cls;
        card.innerHTML = `<h2>${{title}} (${{items.length}})</h2>`;
        const ul = document.createElement("ul");
        for (const txt of items) {{
          const li = document.createElement("li");
          li.textContent = txt;
          ul.appendChild(li);
        }}
        card.appendChild(ul);
        el.appendChild(card);
      }}

      addSection("Unchanged", "sec-unchanged", r.unchanged || []);
      addSection("Changed", "sec-changed", (r.changed || []).map(c =>
        `${{c.requirement_id}}: "${{c.old_text}}" -> "${{c.new_text}}" (delta: ${{c.hours_delta_low}} to ${{c.hours_delta_high}}h)`
      ));
      addSection("New", "sec-new", (r.new || []).map(n => `${{n.id}}: ${{n.text}}`));
      addSection("Removed", "sec-removed", (r.removed || []).map(rm => `${{rm.id}}: ${{rm.text}}`));

      if (r.out_of_scope_extra_quote && r.out_of_scope_extra_quote.length) {{
        addSection("Out-of-Scope Extra Quote", "sec-removed", r.out_of_scope_extra_quote.map(o =>
          `${{o.title}} (${{o.hours_low}}–${{o.hours_high}}h) — ${{o.reason}}`
        ));
      }}
    }}
    loadReport();
  </script>
</body>
</html>
"""
