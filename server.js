import express from "express";
const app = express();
app.use(express.json({ limit: "1mb" }));
const API_URL = "https://api.meta.ai/v1/responses";
const ALLOWED_ORIGIN = "https://tzone-ui.onrender.com";
const MODELS = ["muse-ember-1.1", "muse-spark-1.3", "muse-wonder-1.0"];
const buckets = new Map();

app.use((req, res, next) => {
  const origin = req.headers.origin;
  if (origin === ALLOWED_ORIGIN) {
    res.setHeader("Access-Control-Allow-Origin", ALLOWED_ORIGIN);
    res.setHeader("Vary", "Origin");
    res.setHeader("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
    res.setHeader("Access-Control-Allow-Headers", "Content-Type");
  }
  if (req.method === "OPTIONS") return res.sendStatus(origin === ALLOWED_ORIGIN ? 204 : 403);
  next();
});

function rateLimit(req, res, next) {
  const now = Date.now(), key = req.ip || "unknown";
  const recent = (buckets.get(key) || []).filter(t => now - t < 60000);
  if (recent.length >= 10) return res.status(429).json({ok:false,error:"Rate limit exceeded. Try again in one minute."});
  recent.push(now); buckets.set(key, recent); next();
}
function outputText(data) {
  if (typeof data.output_text === "string" && data.output_text) return data.output_text;
  const parts = [];
  for (const item of data.output || []) for (const c of item.content || []) {
    if (c.type === "output_text" && typeof c.text === "string") parts.push(c.text);
  }
  return parts.join("\n") || "The model returned no text.";
}
app.get("/healthz", (_req,res) => res.json({ok:true,service:"webweb-model-api",models:MODELS}));
app.get("/api/models", (_req,res) => res.json({models:MODELS}));
app.post("/api/respond", rateLimit, async (req,res) => {
  const input = typeof req.body?.input === "string" ? req.body.input.trim() : "";
  const model = typeof req.body?.model === "string" ? req.body.model : MODELS[0];
  if (!MODELS.includes(model)) return res.status(400).json({ok:false,error:"Unsupported model."});
  if (!input) return res.status(400).json({ok:false,error:"Provide a non-empty input string."});
  if (input.length > 12000) return res.status(413).json({ok:false,error:"Conversation is too long (12,000 characters maximum)."});
  if (!process.env.MODEL_API_KEY) return res.status(503).json({ok:false,error:"MODEL_API_KEY is not configured in Render."});
  try {
    const upstream = await fetch(API_URL,{method:"POST",headers:{Authorization:`Bearer ${process.env.MODEL_API_KEY}`,"Content-Type":"application/json"},body:JSON.stringify({model,input})});
    const data = await upstream.json().catch(()=>({}));
    if (!upstream.ok) return res.status(upstream.status).json({ok:false,error:data.error?.message || data.message || `Meta API returned HTTP ${upstream.status}`});
    res.json({ok:true,model,response:outputText(data)});
  } catch (error) {
    res.status(502).json({ok:false,error:error.message || "Unable to reach Meta Model API."});
  }
});

app.get("/api/titankron/status", (_req, res) => {
  res.json({ ok: true, key_configured: Boolean(process.env.MODEL_API_KEY) });
});

app.post("/api/titankron/probe", rateLimit, async (req, res) => {
  if (!process.env.MODEL_API_KEY) {
    return res.status(503).json({ ok: false, error: "MODEL_API_KEY is not configured on the webweb service." });
  }
  try {
    const upstream = await fetch("https://titankron-router-probe.onrender.com/routing/probe", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-TitanKron-Meta-Key": process.env.MODEL_API_KEY
      },
      body: JSON.stringify(req.body ?? {})
    });
    const raw = await upstream.text();
    let data;
    try { data = JSON.parse(raw); }
    catch { data = { ok: false, error: raw || "Diagnostic service returned a non-JSON response." }; }
    res.status(upstream.status).json(data);
  } catch (error) {
    res.status(502).json({ ok: false, error: error.message || "Could not reach TitanKron diagnostic service." });
  }
});

app.get("/",(_req,res)=>res.json({service:"webweb-model-api",ui:"https://tzone-ui.onrender.com/muse.html"}));
app.listen(process.env.PORT || 3000,"0.0.0.0",()=>console.log("webweb model API listening"));
