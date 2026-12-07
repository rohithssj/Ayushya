import type {
  AnalysisApiRequest,
  AnalysisApiResponse,
  AnalysisApiErrorResponse,
  IngredientInput,
} from "@/features/rag/types/analysis_api";
import type { Jurisdiction } from "@/features/rag/types/retrieval_api";

const STORAGE_PREFIX = "ayushya_analysis_";

function saveAnalysis(data: AnalysisApiResponse): AnalysisApiResponse {
  if (typeof window !== "undefined" && window.sessionStorage) {
    try {
      window.sessionStorage.setItem(`${STORAGE_PREFIX}${data.id}`, JSON.stringify(data));
      window.sessionStorage.setItem(`${STORAGE_PREFIX}latest`, JSON.stringify(data));
    } catch (e) {
      console.warn("Could not save analysis to sessionStorage:", e);
    }
  }
  return data;
}

function createUnavailableAnalysis(payload: AnalysisApiRequest, reason: string): AnalysisApiResponse {
  const id = `analysis-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
  const category = payload.category || payload.proposed_classification || "no_preference";
  const form = payload.form || "Tablet";
  const evidenceReason = "No legal conclusions were generated.";

  return saveAnalysis({
    id,
    productName: payload.productName,
    category,
    form,
    description: payload.description || payload.intended_use || "",
    ingredients: payload.ingredients,
    jurisdiction: payload.jurisdiction,
    query: `Product formulation analysis for "${payload.productName}" (${category}, ${form}) in ${payload.jurisdiction} jurisdiction.`,
    answer: null,
    abstained: true,
    abstention_reason: `${reason} ${evidenceReason} Please retry or request human review.`,
    evidence_strength: "insufficient",
    requires_human_review: true,
    citations: [],
    evidence: { selected: [], count: 0 },
    evidence_assessment: {
      strength: "insufficient",
      abstention_recommended: true,
      requires_human_review: true,
      reasons: [reason, evidenceReason],
    },
    createdAt: new Date().toISOString(),
    grounded_summary: null,
    analysis_id: id,
    domains_queried: [],
    query_count: 0,
  });
}

export async function submitProductAnalysis(
  payload: AnalysisApiRequest
): Promise<AnalysisApiResponse> {
  let res: Response;
  try {
    res = await fetch("/api/analysis", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(9500),
    });
  } catch {
    return createUnavailableAnalysis(
      payload,
      "The analysis service did not respond within 9.5 seconds.",
    );
  }

  if (!res.ok) {
    let errorMsg = "Product analysis failed.";
    try {
      const errData: AnalysisApiErrorResponse = await res.json();
      if (errData.error?.message) {
        errorMsg = errData.error.message;
      }
    } catch {
      // Ignore JSON error
    }
    if (res.status >= 500) {
      return createUnavailableAnalysis(payload, "The analysis service could not complete the request.");
    }
    throw new Error(errorMsg);
  }

  const data: AnalysisApiResponse = await res.json();
  return saveAnalysis(data);
}

export function getStoredAnalysis(id: string): AnalysisApiResponse | null {
  if (typeof window === "undefined" || !window.sessionStorage) {
    return null;
  }

  try {
    // 1. Check specific id exact key
    const item = window.sessionStorage.getItem(`${STORAGE_PREFIX}${id}`);
    if (item) {
      return JSON.parse(item);
    }

    // 2. Check if latest matches
    const latest = window.sessionStorage.getItem(`${STORAGE_PREFIX}latest`);
    if (latest) {
      const parsed: AnalysisApiResponse = JSON.parse(latest);
      if (parsed.id === id || parsed.id?.toLowerCase() === id?.toLowerCase() || id === "latest") {
        return parsed;
      }
    }

    // 3. Scan all session storage keys matching prefix for a matching parsed.id
    for (let i = 0; i < window.sessionStorage.length; i++) {
      const key = window.sessionStorage.key(i);
      if (key && key.startsWith(STORAGE_PREFIX) && key !== `${STORAGE_PREFIX}latest`) {
        const raw = window.sessionStorage.getItem(key);
        if (raw) {
          try {
            const parsed: AnalysisApiResponse = JSON.parse(raw);
            if (parsed.id === id || parsed.id?.toLowerCase() === id?.toLowerCase()) {
              return parsed;
            }
          } catch {
            // Ignore parse errors for stale keys
          }
        }
      }
    }
  } catch (e) {
    console.warn("Could not read analysis from sessionStorage:", e);
  }

  return null;
}
