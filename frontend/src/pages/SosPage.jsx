import { useState, useEffect, useRef, useCallback } from "react";
import { apiFetch, FLOOD_LABELS } from "../api";

// ── Chatbot Phases ───────────────────────────────────────────────────────────
const PHASE = {
  VICTIM_COUNT: 0,
  LOCATION: 1,
  FLOOD_LEVEL: 2,
  HAZARDS: 3,
  COMMENTS: 4,
  VICTIM_LOOP: 5,
  SIMPLIFIED_LOOP: 6,
  SUBMITTING: 7,
  RESULT: 8,
};

const HAZARDS_OPTIONS = [
  "Fire Hazards",
  "Electrical Shortages",
  "Sewage Contamination",
  "None",
];

function ChatBubble({ from, children, animate }) {
  const isBot = from === "bot";
  return (
    <div className={`flex ${isBot ? "justify-start" : "justify-end"} mb-4 ${animate ? "chat-bubble-enter" : ""}`}>
      <div
        className={`max-w-[85%] px-4 py-3 rounded-none text-sm leading-relaxed ${
          isBot
            ? "bg-[#F0F2F5] border border-[#c8d2de] text-[#1f2733]"
            : "bg-[#11357a] text-white shadow-md"
        }`}
      >
        {isBot && <div className="text-[9px] text-[#11357a] font-bold uppercase tracking-widest mb-1">Sentinel</div>}
        {children}
      </div>
    </div>
  );
}

// ── Location picker: map with a draggable pin (replaces raw lat/lon UX) ──────
// Uses the same CDN Leaflet + CARTO tiles as the admin dashboard. The pin is
// draggable (and the map tappable) so a victim can CORRECT a bad GPS fix,
// which a coordinate readout never allowed.
function LocationPicker({ lat, lon, onChange }) {
  const mapRef = useRef(null);
  const mapInstance = useRef(null);
  const markerRef = useRef(null);

  useEffect(() => {
    if (mapInstance.current || !mapRef.current) return;
    let cancelled = false;
    const tryInit = () => {
      if (cancelled || mapInstance.current) return;
      // Leaflet is injected async from a CDN — poll until it lands.
      if (!window.L || !mapRef.current) { setTimeout(tryInit, 100); return; }
      const L = window.L;
      const la = parseFloat(lat) || 8.5150;
      const lo = parseFloat(lon) || 76.9300;
      const map = L.map(mapRef.current, { center: [la, lo], zoom: 16 });
      L.tileLayer("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png", {
        attribution: "© OpenStreetMap © CARTO", maxZoom: 19,
      }).addTo(map);
      const icon = L.divIcon({
        className: "", iconSize: [22, 22], iconAnchor: [11, 11],
        html: '<div style="width:18px;height:18px;border-radius:50%;background:#c1121f;border:3px solid #fff;box-shadow:0 0 0 2px #c1121f;"></div>',
      });
      const marker = L.marker([la, lo], { icon, draggable: true }).addTo(map);
      marker.on("dragend", () => {
        const p = marker.getLatLng();
        onChange(p.lat.toFixed(6), p.lng.toFixed(6));
      });
      map.on("click", (e) => {
        marker.setLatLng(e.latlng);
        onChange(e.latlng.lat.toFixed(6), e.latlng.lng.toFixed(6));
      });
      mapInstance.current = map;
      markerRef.current = marker;
    };
    tryInit();
    return () => { cancelled = true; };
  }, []);

  // Follow external coordinate changes (late GPS fix, manual field edits).
  useEffect(() => {
    const map = mapInstance.current;
    const marker = markerRef.current;
    const la = parseFloat(lat);
    const lo = parseFloat(lon);
    if (!map || !marker || Number.isNaN(la) || Number.isNaN(lo)) return;
    const cur = marker.getLatLng();
    if (Math.abs(cur.lat - la) > 1e-6 || Math.abs(cur.lng - lo) > 1e-6) {
      marker.setLatLng([la, lo]);
      map.setView([la, lo], map.getZoom());
    }
  }, [lat, lon]);

  return (
    <div className="relative z-0">
      <div ref={mapRef} className="h-[240px] w-full border border-[#c8d2de] rounded-none" />
      <div className="text-[10px] text-[#54606e] mt-1.5">
        Drag the red pin (or tap the map) if the marked point is not your exact location.
      </div>
    </div>
  );
}

function TypingIndicator() {
  return (
    <div className="flex justify-start mb-4">
      <div className="bg-[#F0F2F5] border border-[#c8d2de] px-4 py-3 rounded-none">
        <div className="flex gap-1.5">
          <span className="typing-dot w-2 h-2 rounded-full bg-[#11357a]" style={{ animationDelay: "0s" }}></span>
          <span className="typing-dot w-2 h-2 rounded-full bg-[#11357a]" style={{ animationDelay: "0.2s" }}></span>
          <span className="typing-dot w-2 h-2 rounded-full bg-[#11357a]" style={{ animationDelay: "0.4s" }}></span>
        </div>
      </div>
    </div>
  );
}

function GovFooter() {
  return (
    <footer className="bg-[#E9ECEF] border-t-2 border-[#FFD700] mt-auto">
      <div className="max-w-6xl mx-auto px-6 py-10 grid grid-cols-1 md:grid-cols-3 gap-8 text-sm">
        {/* Column 1: Regulatory */}
        <div>
          <h3 className="text-[#11357a] font-bold text-sm uppercase tracking-wider mb-3">Kerala Flood Rescue Portal</h3>
          <ul className="space-y-2 text-[#54606e]">
            <li><span className="font-semibold text-[#1f2733]">Legal Compliance:</span> Operating under DM Act 2005, Sec 30, 34, & 38</li>
            <li><span className="font-semibold text-[#1f2733]">Data Policy:</span> Aadhaar-based tracking for life-safety only</li>
            <li><span className="font-semibold text-[#1f2733]">Incorruptibility:</span> Automated triage removes human bias from resource allocation</li>
          </ul>
        </div>
        {/* Column 2: Resources */}
        <div>
          <h3 className="text-[#11357a] font-bold text-sm uppercase tracking-wider mb-3">Resources & Links</h3>
          <ul className="space-y-2">
            <li><a href="https://sdma.kerala.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#11357a] hover:underline">KSDMA Official Portal</a></li>
            <li><a href="https://sachet.ndma.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#11357a] hover:underline">NDMA Sachet Alerts</a></li>
            <li><a href="https://www.kseb.in/" target="_blank" rel="noopener noreferrer" className="text-[#11357a] hover:underline">KSEB Safety Manual</a></li>
            <li><a href="https://ffs.india-water.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#11357a] hover:underline">CWC Flood Forecasting</a></li>
          </ul>
        </div>
        {/* Column 3: Contact */}
        <div>
          <h3 className="text-[#11357a] font-bold text-sm uppercase tracking-wider mb-3">Contact & Help</h3>
          <ul className="space-y-2 text-[#54606e]">
            <li><span className="font-semibold text-[#1f2733]">State EOC:</span> 1070 &nbsp;|&nbsp; <span className="font-semibold text-[#1f2733]">District EOC:</span> 1077</li>
            <li><span className="font-semibold text-[#1f2733]">Police:</span> 100 &nbsp;|&nbsp; <span className="font-semibold text-[#1f2733]">Fire & Rescue:</span> 101</li>
            <li><span className="font-semibold text-[#1f2733]">System Admin:</span> <a href="mailto:dev.grace@sentinel.in" className="text-[#11357a]">dev.grace@sentinel.in</a></li>
          </ul>
        </div>
      </div>
      <div className="border-t border-[#c8d2de] text-center py-3 text-[11px] text-[#7a8694]">
        © 2025 Kerala Flood Rescue Portal, Kerala State Disaster Management Authority &nbsp;|&nbsp; DM Act 2005 Compliant
      </div>
    </footer>
  );
}

export default function SosPage() {
  const [phase, setPhase] = useState(PHASE.VICTIM_COUNT);
  const [messages, setMessages] = useState([]);
  const [typing, setTyping] = useState(false);
  const chatRef = useRef(null);
  const [clock, setClock] = useState(new Date());

  // ── Collected Data ───────────────────────────────────────────────────────
  const [victimCount, setVictimCount] = useState("");
  const [lat, setLat] = useState("");
  const [lon, setLon] = useState("");
  const [locationReady, setLocationReady] = useState(false);
  const [floodLevel, setFloodLevel] = useState(null);
  const [hazards, setHazards] = useState([]);
  const [comments, setComments] = useState("");

  // Victim loop state
  const [currentVictimIdx, setCurrentVictimIdx] = useState(0);
  const [victimDetails, setVictimDetails] = useState([]);
  const [simplifiedVictims, setSimplifiedVictims] = useState([]);

  // Current victim form
  const [vName, setVName] = useState("");
  const [vPhone, setVPhone] = useState("");
  const [vAadhaar, setVAadhaar] = useState("");
  const [vCategory, setVCategory] = useState("Male");
  const [vLgbtq, setVLgbtq] = useState(false);
  const [vDisability, setVDisability] = useState(false);
  const [vMedical, setVMedical] = useState(false);
  const [vSeverity, setVSeverity] = useState("Low");
  const [vPhoneError, setVPhoneError] = useState("");
  const [vAadhaarError, setVAadhaarError] = useState("");

  // Simplified victim form
  const [svCategory, setSvCategory] = useState("Male");
  const [svMedical, setSvMedical] = useState(false);
  const [svSeverity, setSvSeverity] = useState("Low");

  // Result
  const [sosResult, setSosResult] = useState(null);

  // How many full-detail victims to collect
  const fullDetailCount = victimCount > 10 ? 2 : parseInt(victimCount) || 0;
  const simplifiedCount = victimCount > 10 ? parseInt(victimCount) - 2 : 0;

  // ── Real-time clock ────────────────────────────────────────────────────
  useEffect(() => {
    const iv = setInterval(() => setClock(new Date()), 1000);
    return () => clearInterval(iv);
  }, []);

  // ── Leaflet (CDN) for the location-picker map — same source as /admin ──
  useEffect(() => {
    if (!document.getElementById("leaflet-css")) {
      const link = document.createElement("link");
      link.id = "leaflet-css"; link.rel = "stylesheet";
      link.href = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css";
      document.head.appendChild(link);
    }
    if (!window.L) {
      const s = document.createElement("script");
      s.src = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js";
      document.head.appendChild(s);
    }
  }, []);

  // ── Auto-scroll chat ─────────────────────────────────────────────────────
  useEffect(() => {
    if (chatRef.current) chatRef.current.scrollTop = chatRef.current.scrollHeight;
  }, [messages, typing, phase]);

  // ── Bot message helper ────────────────────────────────────────────────────
  const addBot = useCallback((text, delay = 600) => {
    setTyping(true);
    setTimeout(() => {
      setMessages((prev) => [...prev, { from: "bot", text }]);
      setTyping(false);
    }, delay);
  }, []);

  const addUser = useCallback((text) => {
    setMessages((prev) => [...prev, { from: "user", text }]);
  }, []);

  // ── Initial message ──────────────────────────────────────────────────────
  useEffect(() => {
    const initial = setTimeout(() => {
      addBot("Emergency SOS: Kerala Flood Rescue Portal\n\nI'll guide you through the rescue request process. Your location will be auto-detected.\n\nQ1: How many victims require rescue?", 300);
    }, 0);
    // Auto-detect GPS
    if ("geolocation" in navigator) {
      navigator.geolocation.getCurrentPosition(
        (pos) => {
          setLat(pos.coords.latitude.toFixed(6));
          setLon(pos.coords.longitude.toFixed(6));
          setLocationReady(true);
        },
        () => {
          setLat("8.5150");
          setLon("76.9300");
          setLocationReady(true);
        },
        { enableHighAccuracy: true, timeout: 10000 }
      );
    } else {
      setTimeout(() => {
        setLat("8.5150");
        setLon("76.9300");
        setLocationReady(true);
      }, 0);
    }
    return () => clearTimeout(initial);
  }, [addBot]);

  // ── Phase Handlers ────────────────────────────────────────────────────────
  const handleVictimCount = () => {
    const n = parseInt(victimCount);
    if (!n || n < 1) return;
    addUser(`${n} victim${n > 1 ? "s" : ""}`);
    setPhase(PHASE.LOCATION);
    setTimeout(() => {
      if (locationReady) {
        addBot(`Location auto-detected. Check the RED PIN on the map below - is that where you are?\n\nIf it is off, drag the pin (or tap the map) to your exact spot, then press "Confirm Location".\n\nIn poor connectivity, read the coordinate numbers under the map over phone/radio to a dispatcher.`);
      } else {
        addBot("Detecting your location... Please wait, or place the pin on the map manually.");
      }
    }, 700);
  };

  const handleLocationConfirm = () => {
    if (!lat || !lon) return;
    addUser(`📍 Location confirmed: ${lat}, ${lon}`);
    setPhase(PHASE.FLOOD_LEVEL);
    setTimeout(() => {
      addBot("Q3: Select current Flood Level:\n\n🟢 Level 1 (Ankle): Water is low; you can stand. Watch for hidden drains.\n🟡 Level 2 (Waist): Water is deep/strong; dangerous to move.\n🔴 Level 3 (Overhead): Ground floor submerged; you are on a roof or upper floor.\n⚫ Level 4 (Total Isolation): Completely cut off from all sides; needs helicopter airlift.\n🔵 Level 5 (Bridge/Road Collapse): Infrastructure destroyed; Army rescue needed.");
    }, 700);
  };

  const handleFloodLevel = (level) => {
    setFloodLevel(level);
    addUser(FLOOD_LABELS[level]);
    setPhase(PHASE.HAZARDS);
    setTimeout(() => {
      addBot("Q4: Are there any specific hazards? (Select all that apply)");
    }, 700);
  };

  const handleHazards = () => {
    const selected = hazards.length === 0 || hazards.includes("None") ? ["None"] : hazards;
    addUser(`Hazards: ${selected.join(", ")}`);
    setPhase(PHASE.COMMENTS);
    setTimeout(() => {
      addBot('Q5: Any extra comments? (e.g., elderly persons, structural damage, urgency notes)\n\nType your comment or click "Skip" to proceed.');
    }, 700);
  };

  const handleComments = (skip = false) => {
    const text = skip ? "(no comment)" : comments;
    addUser(text);
    setPhase(PHASE.VICTIM_LOOP);
    setCurrentVictimIdx(0);
    const n = parseInt(victimCount);
    const detailCount = n > 10 ? 2 : n;
    setTimeout(() => {
      if (n > 10) {
        addBot(`You have ${n} victims. I'll collect full details for 2 primary contacts, then simplified info for the remaining ${n - 2}.`);
      }
      setTimeout(() => {
        addBot(`📋 Please provide details for Victim #1 of ${detailCount}:`);
      }, n > 10 ? 1200 : 700);
    }, 700);
  };

  const handleVictimSubmit = () => {
    // Validate phone
    const cleanPhone = vPhone.replace(/\D/g, "");
    if (cleanPhone.length !== 10) {
      setVPhoneError("Phone number must be exactly 10 digits");
      return;
    }
    setVPhoneError("");
    // Validate Aadhaar
    const cleanAadhaar = vAadhaar.replace(/\D/g, "");
    if (cleanAadhaar.length !== 12) {
      setVAadhaarError("Aadhaar ID must be exactly 12 digits");
      return;
    }
    setVAadhaarError("");

    const detail = {
      name: vName,
      phone: cleanPhone,
      aadhaar: cleanAadhaar,
      category: vCategory,
      lgbtq_shelter: vLgbtq,
      disability_access: vDisability,
      medical_need: vMedical,
      severity: vMedical ? vSeverity : "Low",
    };

    const updated = [...victimDetails, detail];
    setVictimDetails(updated);
    addUser(`Victim #${currentVictimIdx + 1}: ${vName} (${vCategory}): ${vMedical ? `Medical ${vSeverity}` : "No medical need"}`);

    // Reset form
    setVName("");
    setVPhone("");
    setVAadhaar("");
    setVCategory("Male");
    setVLgbtq(false);
    setVDisability(false);
    setVMedical(false);
    setVSeverity("Low");

    const nextIdx = currentVictimIdx + 1;
    if (nextIdx < fullDetailCount) {
      setCurrentVictimIdx(nextIdx);
      setTimeout(() => {
        addBot(`📋 Please provide details for Victim #${nextIdx + 1} of ${fullDetailCount}:`);
      }, 700);
    } else if (simplifiedCount > 0) {
      setPhase(PHASE.SIMPLIFIED_LOOP);
      setCurrentVictimIdx(0);
      setTimeout(() => {
        addBot(`Now provide simplified info for the remaining ${simplifiedCount} victims.\n\nVictim #${fullDetailCount + 1} of ${parseInt(victimCount)}:`);
      }, 700);
    } else {
      submitSOS(updated, []);
    }
  };

  const handleSimplifiedSubmit = () => {
    const sv = {
      category: svCategory,
      medical_need: svMedical,
      severity: svMedical ? svSeverity : "Low",
    };
    const updated = [...simplifiedVictims, sv];
    setSimplifiedVictims(updated);
    addUser(`Victim #${fullDetailCount + currentVictimIdx + 1}: ${svCategory}: ${svMedical ? svSeverity : "No medical"}`);

    setSvCategory("Male");
    setSvMedical(false);
    setSvSeverity("Low");

    const nextIdx = currentVictimIdx + 1;
    if (nextIdx < simplifiedCount) {
      setCurrentVictimIdx(nextIdx);
      setTimeout(() => {
        addBot(`Victim #${fullDetailCount + nextIdx + 1} of ${parseInt(victimCount)}:`);
      }, 500);
    } else {
      submitSOS(victimDetails, updated);
    }
  };

  // ── Submit SOS ────────────────────────────────────────────────────────────
  const submitSOS = async (details, simplified) => {
    setPhase(PHASE.SUBMITTING);
    addBot("Submitting your SOS to Kerala Flood Rescue Portal dispatchers...");

    const payload = {
      victim_count: parseInt(victimCount),
      lat: parseFloat(lat),
      lon: parseFloat(lon),
      flood_level: floodLevel,
      hazards: hazards.filter((h) => h !== "None"),
      extra_comments: comments || null,
      victims: details,
      simplified_victims: simplified,
    };

    const res = await apiFetch("/sos", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    if (res.error) {
      if (res.data?.detail?.status === "FRAUD_ALERT") {
        addBot(`FRAUD ALERT: ${res.data.detail.message}`);
      } else {
        addBot(`Error: ${JSON.stringify(res.data?.detail || res.message || "Submission failed")}`);
      }
      setPhase(PHASE.VICTIM_COUNT);
    } else {
      setSosResult(res.data);
      setPhase(PHASE.RESULT);
    }
  };

  // Aadhaar glow check
  const aadhaarClean = vAadhaar.replace(/\D/g, "");
  const aadhaarValid = aadhaarClean.length === 12;

  // ── Render ────────────────────────────────────────────────────────────────
  return (
    <div className="min-h-screen bg-[var(--bg-light)] text-[#1f2733] flex flex-col">
      <div className="gov-tricolor" />
      {/* Header */}
      <header className="bg-white border-b-2 border-[#11357a] py-3 px-6 sticky top-0 z-50">
        <div className="max-w-6xl mx-auto flex items-center gap-4">
          {/* Left logos */}
          <img src="/emblem-india.png" alt="National Emblem of India" className="h-12 w-auto object-contain" />
          <img src="/azadi-logo.png" alt="Azadi Ka Amrit Mahotsav" className="h-14 w-auto object-contain hidden sm:block" />
          <div className="border-l border-[#c8d2de] pl-4 ml-1">
            <h1 className="text-lg font-bold tracking-wide text-[#11357a]">KERALA FLOOD RESCUE PORTAL</h1>
            <div className="text-[9px] text-[#54606e] tracking-[0.15em] mt-0.5">
              EMERGENCY TRIAGE CHATBOT &nbsp;&middot;&nbsp; Government of Kerala &nbsp;&middot;&nbsp; കേരള സർക്കാർ
            </div>
          </div>
          <div className="ml-auto flex items-center gap-4">
            <img src="/ksdma-logo.png" alt="KSDMA" className="h-14 w-auto object-contain hidden md:block" />
            <div className="text-right hidden sm:block">
              <div className="text-xs font-mono text-[#11357a] font-bold">{clock.toLocaleTimeString()}</div>
              <div className="text-[9px] text-[#7a8694]">{clock.toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })}</div>
            </div>
            <a href="/admin" className="text-[10px] text-[#54606e] hover:text-[#11357a] uppercase tracking-widest transition-colors font-semibold border border-[#c8d2de] px-3 py-1.5 rounded-none hover:border-[#11357a]/40">
              Admin →
            </a>
          </div>
        </div>
      </header>

      {/* Chat Area */}
      <div ref={chatRef} className="flex-1 overflow-y-auto p-4 md:p-6 max-w-3xl w-full mx-auto space-y-1">
        {messages.map((msg, i) => (
          <ChatBubble key={i} from={msg.from} animate={i === messages.length - 1}>
            <div className="whitespace-pre-wrap">{msg.text}</div>
          </ChatBubble>
        ))}
        {typing && <TypingIndicator />}

        {/* ── Phase 0: Victim Count ──────────────────────────────────────── */}
        {phase === PHASE.VICTIM_COUNT && (
          <div className="sos-input-area">
            <input
              type="number"
              min="1"
              value={victimCount}
              onChange={(e) => setVictimCount(e.target.value)}
              placeholder="Number of victims..."
              className="sos-input"
              autoFocus
              onKeyDown={(e) => e.key === "Enter" && handleVictimCount()}
            />
            <button onClick={handleVictimCount} className="sos-btn">Send</button>
          </div>
        )}

        {/* ── Phase 1: Location ──────────────────────────────────────────── */}
        {phase === PHASE.LOCATION && (
          <div className="sos-input-area flex-col gap-3">
            <LocationPicker
              lat={lat}
              lon={lon}
              onChange={(la, lo) => { setLat(la); setLon(lo); }}
            />
            <div className="coord-display">
              <div className="text-[10px] text-[#54606e] uppercase tracking-widest mb-2">
                GPS Coordinates (auto-filled from the pin; for radio readout)
              </div>
              <div className="grid grid-cols-2 gap-3">
                <label className="space-y-1">
                  <span className="text-[10px] text-[#7a8694]">Latitude</span>
                  <input value={lat} onChange={(e) => setLat(e.target.value)} className="sos-input text-center font-mono text-sm" />
                </label>
                <label className="space-y-1">
                  <span className="text-[10px] text-[#7a8694]">Longitude</span>
                  <input value={lon} onChange={(e) => setLon(e.target.value)} className="sos-input text-center font-mono text-sm" />
                </label>
              </div>
            </div>
            <button onClick={handleLocationConfirm} className="sos-btn w-full">
              Confirm Location
            </button>
          </div>
        )}

        {/* ── Phase 2: Flood Level ───────────────────────────────────────── */}
        {phase === PHASE.FLOOD_LEVEL && (
          <div className="sos-input-area flex-col gap-2">
            {[1, 2, 3, 4, 5].map((level) => (
              <button
                key={level}
                onClick={() => handleFloodLevel(level)}
                className={`w-full text-left px-4 py-3 rounded-none border text-sm font-medium transition-all ${
                  level === 1
                    ? "border-[#2E7D32]/40 hover:bg-[#2E7D32]/8 text-[#2E7D32]"
                    : level === 2
                    ? "border-[#F57F17]/40 hover:bg-[#F57F17]/8 text-[#F57F17]"
                    : level === 3
                    ? "border-[#D32F2F]/40 hover:bg-[#D32F2F]/8 text-[#D32F2F]"
                    : level === 4
                    ? "border-[#4A148C]/40 hover:bg-[#4A148C]/8 text-[#4A148C]"
                    : "border-[#11357a]/40 hover:bg-[#11357a]/8 text-[#11357a]"
                }`}
              >
                {FLOOD_LABELS[level]}
              </button>
            ))}
          </div>
        )}

        {/* ── Phase 3: Hazards ───────────────────────────────────────────── */}
        {phase === PHASE.HAZARDS && (
          <div className="sos-input-area flex-col gap-2">
            {HAZARDS_OPTIONS.map((h) => (
              <label
                key={h}
                className={`flex items-center gap-3 px-4 py-3 rounded-none border cursor-pointer transition-all ${
                  hazards.includes(h)
                    ? "border-[#11357a]/50 bg-[#11357a]/5"
                    : "border-[#c8d2de] hover:border-[#11357a]/30"
                }`}
              >
                <input
                  type="checkbox"
                  checked={hazards.includes(h)}
                  onChange={(e) => {
                    if (h === "None") {
                      setHazards(e.target.checked ? ["None"] : []);
                    } else {
                      setHazards((prev) =>
                        e.target.checked
                          ? [...prev.filter((x) => x !== "None"), h]
                          : prev.filter((x) => x !== h)
                      );
                    }
                  }}
                  className="rounded border-[#c8d2de] text-[#11357a] focus:ring-[#11357a]"
                />
                <span className="text-sm text-[#1f2733]">{h}</span>
              </label>
            ))}
            <button onClick={handleHazards} className="sos-btn w-full mt-2">
              Confirm Hazards
            </button>
          </div>
        )}

        {/* ── Phase 4: Comments ──────────────────────────────────────────── */}
        {phase === PHASE.COMMENTS && (
          <div className="sos-input-area flex-col gap-2">
            <textarea
              value={comments}
              onChange={(e) => setComments(e.target.value)}
              placeholder="Elderly persons, structural damage, urgency..."
              className="sos-input min-h-[80px] resize-none"
              rows={3}
            />
            <div className="flex gap-2">
              <button onClick={() => handleComments(true)} className="sos-btn-secondary flex-1">
                Skip
              </button>
              <button onClick={() => handleComments(false)} className="sos-btn flex-1">
                Submit Comment
              </button>
            </div>
          </div>
        )}

        {/* ── Phase 5: Full Victim Details Loop ──────────────────────────── */}
        {phase === PHASE.VICTIM_LOOP && (
          <div className="sos-input-area flex-col gap-3">
            <div className="text-[10px] text-[#11357a] font-bold uppercase tracking-widest">
              Victim #{currentVictimIdx + 1} of {fullDetailCount}
            </div>
            <input value={vName} onChange={(e) => setVName(e.target.value)} placeholder="Victim Name" className="sos-input" />
            <div>
              <input
                value={vPhone}
                onChange={(e) => { setVPhone(e.target.value); setVPhoneError(""); }}
                placeholder="Phone (10 digits)"
                className={`sos-input ${vPhoneError ? "!border-[#D32F2F]" : ""}`}
                maxLength={10}
              />
              {vPhoneError && <div className="text-[#D32F2F] text-[11px] mt-1 font-semibold">{vPhoneError}</div>}
            </div>
            <div>
              <input
                value={vAadhaar}
                onChange={(e) => { setVAadhaar(e.target.value); setVAadhaarError(""); }}
                placeholder="Aadhaar ID (12 digits)"
                className={`sos-input ${vAadhaarError ? "!border-[#D32F2F]" : ""} ${aadhaarValid ? "aadhaar-valid" : ""}`}
                maxLength={12}
              />
              {vAadhaarError && <div className="text-[#D32F2F] text-[11px] mt-1 font-semibold">{vAadhaarError}</div>}
            </div>
            <div className="grid grid-cols-3 gap-2">
              {["Male", "Female", "Child"].map((c) => (
                <button
                  key={c}
                  onClick={() => setVCategory(c)}
                  className={`px-3 py-2 rounded-none text-xs font-semibold border transition-all ${
                    vCategory === c
                      ? "bg-[#11357a]/10 border-[#11357a]/50 text-[#11357a]"
                      : "border-[#c8d2de] text-[#7a8694] hover:border-[#11357a]/30"
                  }`}
                >
                  {c}
                </button>
              ))}
            </div>
            <div className="flex gap-4">
              <label className="flex items-center gap-2 cursor-pointer text-[11px] text-[#54606e] uppercase">
                <input
                  type="checkbox"
                  checked={vLgbtq}
                  onChange={(e) => setVLgbtq(e.target.checked)}
                  className="rounded border-[#c8d2de] text-[#7B1FA2] focus:ring-[#7B1FA2]"
                />
                LGBTQIA+ Shelter
              </label>
              <label className="flex items-center gap-2 cursor-pointer text-[11px] text-[#54606e] uppercase">
                <input
                  type="checkbox"
                  checked={vDisability}
                  onChange={(e) => setVDisability(e.target.checked)}
                  className="rounded border-[#c8d2de] text-[#F57F17] focus:ring-[#F57F17]"
                />
                Disability Access
              </label>
            </div>
            <div className="flex items-center gap-4">
              <label className="flex items-center gap-2 cursor-pointer text-[11px] text-[#54606e] uppercase">
                <input
                  type="checkbox"
                  checked={vMedical}
                  onChange={(e) => setVMedical(e.target.checked)}
                  className="rounded border-[#c8d2de] text-[#D32F2F] focus:ring-[#D32F2F]"
                />
                Medical Need
              </label>
              {vMedical && (
                <select
                  value={vSeverity}
                  onChange={(e) => setVSeverity(e.target.value)}
                  className="sos-input w-auto"
                >
                  <option>Critical</option>
                  <option>High</option>
                  <option>Medium</option>
                  <option>Low</option>
                </select>
              )}
            </div>
            <button
              onClick={handleVictimSubmit}
              disabled={!vName || !vPhone || !vAadhaar}
              className="sos-btn w-full disabled:opacity-40 disabled:cursor-not-allowed"
            >
              Submit Victim #{currentVictimIdx + 1}
            </button>
          </div>
        )}

        {/* ── Phase 6: Simplified Victim Loop ────────────────────────────── */}
        {phase === PHASE.SIMPLIFIED_LOOP && (
          <div className="sos-input-area flex-col gap-3">
            <div className="text-[10px] text-[#F57F17] font-bold uppercase tracking-widest">
              Simplified: Victim #{fullDetailCount + currentVictimIdx + 1} of {victimCount}
            </div>
            <div className="grid grid-cols-3 gap-2">
              {["Male", "Female", "Child"].map((c) => (
                <button
                  key={c}
                  onClick={() => setSvCategory(c)}
                  className={`px-3 py-2 rounded-none text-xs font-semibold border transition-all ${
                    svCategory === c
                      ? "bg-[#11357a]/10 border-[#11357a]/50 text-[#11357a]"
                      : "border-[#c8d2de] text-[#7a8694] hover:border-[#11357a]/30"
                  }`}
                >
                  {c}
                </button>
              ))}
            </div>
            <div className="flex items-center gap-4">
              <label className="flex items-center gap-2 cursor-pointer text-[11px] text-[#54606e] uppercase">
                <input
                  type="checkbox"
                  checked={svMedical}
                  onChange={(e) => setSvMedical(e.target.checked)}
                  className="rounded border-[#c8d2de] text-[#D32F2F] focus:ring-[#D32F2F]"
                />
                Medical Need
              </label>
              {svMedical && (
                <select
                  value={svSeverity}
                  onChange={(e) => setSvSeverity(e.target.value)}
                  className="sos-input w-auto"
                >
                  <option>Critical</option>
                  <option>High</option>
                  <option>Medium</option>
                  <option>Low</option>
                </select>
              )}
            </div>
            <button onClick={handleSimplifiedSubmit} className="sos-btn w-full">
              Submit
            </button>
          </div>
        )}

        {/* ── Phase 7: Submitting ────────────────────────────────────────── */}
        {phase === PHASE.SUBMITTING && <TypingIndicator />}

        {/* ── Phase 8: Result ────────────────────────────────────────────── */}
        {phase === PHASE.RESULT && sosResult && (
          <div className="space-y-4">
            <ChatBubble from="bot">
              <div className="space-y-3">
                <div className="text-[#006241] font-bold text-sm">SOS Received: Incident #{sosResult.incident_id}</div>
                <div className="text-xs text-[#54606e]">
                  Priority: <span className={`font-bold ${sosResult.priority === "ULTRA_PRIORITY" ? "text-[#D32F2F]" : "text-[#11357a]"}`}>{sosResult.priority}</span>
                  {" • "}Score: <span className="text-[#1f2733] font-bold">{sosResult.priority_score}</span>
                  {" • "}{sosResult.total_victims} victims
                </div>
                <div className="text-xs text-[#54606e]">{sosResult.flood_level_label}</div>
              </div>
            </ChatBubble>

            {/* Coordinate display box — high contrast for radio readout */}
            <div className="coord-readout">
              <div className="text-[10px] uppercase tracking-widest text-[#E65100] font-bold mb-2">
                GPS Coordinates - Read Over Radio
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <div className="text-[10px] text-[#7a8694] uppercase">Latitude</div>
                  <div className="text-xl font-mono font-bold text-[#1f2733] tracking-wider">
                    {sosResult.coordinates.lat}
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-[#7a8694] uppercase">Longitude</div>
                  <div className="text-xl font-mono font-bold text-[#1f2733] tracking-wider">
                    {sosResult.coordinates.lon}
                  </div>
                </div>
              </div>
            </div>

            {/* Per-victim allotments */}
            {sosResult.victim_allotments && sosResult.victim_allotments.length > 0 && (
              <div className="bg-white border border-[#c8d2de] rounded-none p-4 space-y-3 shadow-sm">
                <div className="text-[10px] uppercase tracking-widest text-[#11357a] font-bold">
                  Victim Allotments
                </div>
                {sosResult.victim_allotments.map((va, i) => (
                  <div key={i} className="flex justify-between items-center p-3 bg-[#F8F9FA] rounded-none border border-[#c8d2de]">
                    <div>
                      <div className="text-sm font-semibold text-[#1f2733]">{va.name}</div>
                      <div className="text-[10px] text-[#7a8694] font-mono">{va.aadhaar_masked}</div>
                    </div>
                    <div className="text-right">
                      <div className="text-xs text-[#006241] font-bold">
                        {va.destination_type}: {va.destination}
                      </div>
                      {va.eta_minutes && (
                        <div className="text-[10px] text-[#54606e]">
                          ETA: {va.eta_minutes} min | {va.distance_km} km
                        </div>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}

            <button
              onClick={() => window.location.reload()}
              className="sos-btn-secondary w-full"
            >
              Submit Another SOS
            </button>
          </div>
        )}
      </div>

      {/* Footer */}
      <GovFooter />
    </div>
  );
}
