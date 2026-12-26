import { state } from "./state.js";

export async function apiFetch(url, options = {}) {
  const opts = { ...options };
  opts.headers = { "X-Relay-Client": "1", ...(opts.headers || {}) };
  if (opts.body && typeof opts.body === "object") {
    opts.headers = { "Content-Type": "application/json", ...opts.headers };
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `HTTP ${res.status}`);
  }
  return data;
}

// ------------------------------------------------------------------
// Model & Effort Catalog State Helpers
// ------------------------------------------------------------------
export function syncModelAndEffortForProvider(provider, preferredModel = null, preferredEffort = null) {
  const cat = state.catalogs[provider];
  if (!cat || !cat.models || !cat.models.length) {
    state.selectedModel = preferredModel || null;
    state.selectedEffort = preferredEffort || null;
    return;
  }

  const saved = state.providerPrefs[provider] || {};
  const candidateModel = preferredModel || saved.model || cat.default_model || cat.models[0].id;
  const modelObj = cat.models.find((m) => m.id === candidateModel) || cat.models[0];
  state.selectedModel = modelObj.id;

  const efforts = modelObj.efforts || [];
  if (!efforts.length) {
    state.selectedEffort = null;
  } else {
    const candidateEffort = preferredEffort || saved.effort || modelObj.default_effort || cat.default_effort;
    state.selectedEffort = efforts.includes(candidateEffort) ? candidateEffort : efforts[0];
  }
  state.providerPrefs[provider] = {
    model: state.selectedModel,
    effort: state.selectedEffort,
  };
}

export function stripModelParen(label) {
  return String(label || "")
    .replace(/\s*\([^)]*\)\s*/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function getModelDisplayLabel(provider, modelId) {
  if (!modelId) return "";
  const cat = state.catalogs[provider];
  const found = cat?.models?.find((m) => m.id === modelId);
  return found ? stripModelParen(found.label) : modelId;
}
