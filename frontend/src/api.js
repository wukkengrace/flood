/**
 * api.js - Shared API utility for Sentinel-AI v2.0
 * Used by both /sos and /admin pages.
 */

export const API = import.meta.env.VITE_API_URL || "/api";

// Admin key for protected endpoints (set VITE_ADMIN_KEY to match the backend's
// ADMIN_API_KEY). When neither is set the backend runs in open demo mode.
const ADMIN_KEY = import.meta.env.VITE_ADMIN_KEY || "";

export async function apiFetch(path, opts = {}) {
  try {
    const r = await fetch(API + path, {
      ...opts,
      headers: {
        "Content-Type": "application/json",
        ...(ADMIN_KEY ? { "X-Admin-Key": ADMIN_KEY } : {}),
        ...opts.headers,
      },
    });
    if (!r.ok) {
      let err;
      try {
        err = await r.json();
      } catch {
        err = null;
      }
      return { error: true, status: r.status, data: err };
    }
    return { error: false, data: await r.json() };
  } catch (e) {
    return { error: true, message: e.message };
  }
}

/**
 * Mask Aadhaar for display: XXXX-XXXX-1234
 */
export function maskAadhaar(aadhaar) {
  if (!aadhaar) return "-";
  const digits = aadhaar.replace(/\D/g, "");
  if (digits.length !== 12) return aadhaar;
  return `XXXX-XXXX-${digits.slice(-4)}`;
}

/**
 * Flood level layman labels (matches backend)
 */
export const FLOOD_LABELS = {
  0: "No Flood",
  1: "Level 1: Ankle - Water is low; watch for hidden drains",
  2: "Level 2: Waist - Deep/strong water; dangerous to move",
  3: "Level 3: Overhead - Ground floor submerged; roof/upper floor",
  4: "Level 4: Total Isolation - Completely cut off; needs helicopter airlift",
  5: "Level 5: Bridge/Road Collapse - Infrastructure destroyed; Army rescue needed",
};

export const SEVERITY_COLOR = {
  Critical: "text-[#D32F2F] border-[#D32F2F]/40 bg-[#D32F2F]/8 font-bold",
  High: "text-[#E65100] border-[#E65100]/40 bg-[#E65100]/8",
  Medium: "text-[#F57F17] border-[#F57F17]/40 bg-[#F57F17]/8",
  Low: "text-[#2E7D32] border-[#2E7D32]/40 bg-[#2E7D32]/8",
};

// Official IMD / KSDMA colour-coded warning bands (mirrors backend
// priority_engine.IMD_ALERT_LEVELS). Badge = Tailwind classes, Hex = map markers.
export const ALERT_COLOR = {
  Red: "text-[#D32F2F] border-[#D32F2F]/40 bg-[#D32F2F]/8 font-bold",
  Orange: "text-[#E65100] border-[#E65100]/40 bg-[#E65100]/8 font-bold",
  Yellow: "text-[#B7791F] border-[#F9A825]/50 bg-[#F9A825]/15",
  Green: "text-[#2E7D32] border-[#2E7D32]/40 bg-[#2E7D32]/8",
};
export const ALERT_HEX = { Red: "#D32F2F", Orange: "#E65100", Yellow: "#F9A825", Green: "#2E7D32" };
export const ALERT_META = { Red: "Warning", Orange: "Alert", Yellow: "Watch", Green: "No Warning" };

export const DECISION_COLOR = {
  APPROVED: "text-[#006241] border-[#006241]/40 bg-[#006241]/8",
  REJECTED: "text-[#D32F2F] border-[#D32F2F]/40 bg-[#D32F2F]/8",
  REDIRECTED: "text-[#F57F17] border-[#F57F17]/40 bg-[#F57F17]/8",
  VIP_BLOCKED: "text-[#7B1FA2] border-[#7B1FA2]/40 bg-[#7B1FA2]/8",
  FRAUD_ALERT: "text-[#D32F2F] border-[#D32F2F]/40 bg-[#D32F2F]/8",
  OVERRIDE: "text-[#E65100] border-[#E65100]/40 bg-[#E65100]/8",
  CONSENSUS: "text-[#1A237E] border-[#1A237E]/40 bg-[#1A237E]/8",
};
