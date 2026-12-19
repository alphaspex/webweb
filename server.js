import express from "express";

const app = express();
app.use(express.json({ limit: "1mb" }));

const MODEL = "muse-ember-1.1";
const API_URL = "https://api.meta.ai/v1/responses";
const buckets = new Map();

function rateLimit(req, res, next) {
  const now = Date.now();
  const key = req.ip || "unknown";
  const recent = (buckets.get(key) || []).filter((t) => now - t < 60_000);
  if (recent.length >= 10) return res.status(429).json({ error: "Rate limit exceeded. Try again in one minute." });
  recent.push(now);
  buckets.set(key, recent);
  next();
}

async function callMeta(input) {
  if (!process.env.MODEL_API_KEY) {
    const err = new Error("MODEL_API_KEY is not configured. Add it in Render Environment settings.");
    err.status = 503;
    throw err;
  }
  const response = await fetch(API_URL, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${process.env.MODEL_API_KEY}`,
      "Content-Type": "application/json"
    },
    body: JSON.stringify({ model: MODEL, input })
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const err = new Error(data.error?.message || data.message || `Meta API returned HTTP ${response.status}`);
    err.status = response.status;
    throw err;
  }
  return data;
}

app.get("/healthz", (_req, res) => res.json({ ok: true, service: "muse-ember-api", model: MODEL }));

app.get("/api/test", rateLimit, async (_req, res) => {
  try {
    const data = await callMeta("Reply with exactly: Muse Ember API connection successful.");
    res.json({ ok: true, model: MODEL, response: data.output_text || data.output || data });
  } catch (err) {
    res.status(err.status || 502).json({ ok: false, error: err.message });
  }
});

app.post("/api/respond", rateLimit, async (req, res) => {
  const input = typeof req.body?.input === "string" ? req.body.input.trim() : "";
  if (!input) return res.status(400).json({ error: "Provide a non-empty input string." });
  if (input.length > 12000) return res.status(413).json({ error: "Input is too long (12,000 characters maximum)." });
  try {
    const data = await callMeta(input);
    res.json({ ok: true, model: MODEL, response: data.output_text || data.output || data });
  } catch (err) {
    res.status(err.status || 502).json({ ok: false, error: err.message });
  }
});

app.get("/", (_req, res) => res.type("html").send(`<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Muse Ember 1.1</title><style>
*{box-sizing:border-box}body{margin:0;background:#10131a;color:#eef1f7;font:16px system-ui;display:grid;place-items:center;min-height:100vh;padding:24px}
main{width:min(680px,100%);background:#191f2b;border:1px solid #30394a;border-radius:18px;padding:28px}
h1{margin:0 0 6px;font-size:26px}p{color:#aab4c5;margin:0 0 22px}.tag{font-size:12px;color:#9fb5ff;background:#283653;padding:5px 9px;border-radius:20px}
textarea{width:100%;min-height:130px;background:#101722;color:#fff;border:1px solid #3a465a;border-radius:10px;padding:14px;font:inherit;resize:vertical}
button{background:#dce6ff;color:#172033;border:0;border-radius:10px;padding:11px 16px;font-weight:650;cursor:pointer;margin:12px 8px 0 0}
button:disabled{opacity:.5;cursor:wait}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#101722;border-radius:10px;padding:14px;min-height:52px;color:#d5e0f5}
.status{font-size:13px;color:#aab4c5;margin-top:16px}
</style></head><body><main><span class="tag">META MODEL API</span><h1>Muse Ember 1.1</h1><p>Connected through your Render service. Your API key stays server-side.</p>
<textarea id="prompt" placeholder="Enter a prompt...">Say hello in one sentence.</textarea><div>
<button id="send">Send prompt</button><button id="test">Test API key</button></div>
<h3>Response</h3><pre id="out">Ready.</pre><div class="status" id="status">Model: muse-ember-1.1</div></main>
<script>
const out=document.getElementById("out"),status=document.getElementById("status");
async function run(url,body){out.textContent="Working...";status.textContent="Contacting Meta Model API…";
try{const r=await fetch(url,{method:body?"POST":"GET",headers:body?{"Content-Type":"application/json"}:{},body:body?JSON.stringify(body):undefined});const d=await r.json();out.textContent=d.ok?(typeof d.response==="string"?d.response:JSON.stringify(d.response,null,2)):d.error||"Request failed";status.textContent=d.ok?"Connected · muse-ember-1.1":"Request failed · HTTP "+r.status;}
catch(e){out.textContent=e.message;status.textContent="Connection error";}}
document.getElementById("send").onclick=()=>run("/api/respond",{input:document.getElementById("prompt").value});
document.getElementById("test").onclick=()=>run("/api/test");
</script></body></html>`));

app.listen(process.env.PORT || 3000, "0.0.0.0", () => console.log("Muse Ember API service listening"));
