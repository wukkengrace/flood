import { Fragment, useState, useEffect, useRef, useCallback } from "react";
import { apiFetch, maskAadhaar, SEVERITY_COLOR, DECISION_COLOR, FLOOD_LABELS, API,
         ALERT_COLOR, ALERT_HEX, ALERT_META } from "../api";

const FLOOD_COLORS = {
  1: "#11357a", 2: "#F57F17", 3: "#E65100", 4: "#D32F2F", 5: "#8B0000", 0: "#006241",
};

// Escape attacker-controlled SOS fields before interpolating into Leaflet popup HTML.
// victim_name/phone come straight from the public /sos form — never trust them raw.
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );

function StatCard({ label, value, sub, borderColorCls, textCls }) {
  return (
    <div className={`bg-white border border-[#c8d2de] p-5 relative border-l-[3px] ${borderColorCls}`}>
      <div className="text-[10px] text-[#54606e] uppercase tracking-widest mb-1">{label}</div>
      <div className={`text-3xl font-mono font-bold ${textCls}`}>{value}</div>
      {sub && <div className="text-[11px] text-[#54606e] mt-2">{sub}</div>}
    </div>
  );
}

function CapBar({ avail, total, inclusive }) {
  const pct = total > 0 ? (avail / total) * 100 : 0;
  const color = pct > 30 ? "bg-[#006241]" : pct > 10 ? "bg-[#F57F17]" : "bg-[#D32F2F]";
  return (
    <div className="mt-3">
      <div className="flex justify-between text-[10px] text-[#54606e] mb-1 font-mono">
        <span>{avail}/{total} OPEN</span>
        {inclusive ? <span className="text-[#7B1FA2]">INCL.</span> : null}
      </div>
      <div className="h-2 bg-[#e3e8ef] overflow-hidden border border-[#c8d2de]">
        <div className={`h-full ${color}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function LeafletMap({ incidents, resources, rescueUnits }) {
  const mapRef = useRef(null);
  const mapInstance = useRef(null);
  const markersRef = useRef([]);
  // Leaflet is injected async from a CDN; poll until window.L exists so the map
  // initialises even when the script lands after this component first mounts.
  const [mapReady, setMapReady] = useState(false);

  useEffect(() => {
    if (mapInstance.current || !mapRef.current) return;
    let cancelled = false;
    const tryInit = () => {
      if (cancelled || mapInstance.current) return;
      if (!window.L) { setTimeout(tryInit, 100); return; }
      const L = window.L;
      const map = L.map(mapRef.current, { center: [8.5150, 76.9300], zoom: 12 });
      mapInstance.current = map;
      L.tileLayer("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png", {
        attribution: "© OpenStreetMap © CARTO", maxZoom: 18
      }).addTo(map);
      setMapReady(true);
    };
    tryInit();
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    const map = mapInstance.current;
    if (!map || !window.L) return;
    markersRef.current.forEach(m => map.removeLayer(m));
    markersRef.current = [];

    const mkIcon = (color, symbol) => window.L.divIcon({
      className: "", iconSize: [26, 26], iconAnchor: [13, 13],
      html: `<div style="width:26px;height:26px;border-radius:50%;background:#fff;
            border:2px solid ${color};display:flex;align-items:center;justify-content:center;
            font-size:13px;">${symbol}</div>`
    });

    incidents.forEach(inc => {
      if (!inc.lat || !inc.lon || inc.status === 'Resolved') return;
      // Colour by the official IMD/KSDMA alert band (Step 2). Fall back to the
      // flood gradient / severity if an older backend hasn't tagged the band yet.
      const band = inc.alert_level?.color;
      let c = ALERT_HEX[band]
        || (inc.flood_level > 0 ? FLOOD_COLORS[inc.flood_level]
            : inc.severity === 'Critical' ? '#D32F2F' : inc.severity === 'High' ? '#E65100'
            : inc.severity === 'Medium' ? '#F57F17' : '#006241');
      let ringCls = '';
      let pausedLabel = '';
      const bandLabel = band
        ? `<div style="color:${ALERT_HEX[band]};font-weight:bold;font-size:10px;letter-spacing:0.5px;margin-bottom:2px">${band.toUpperCase()} - ${esc(inc.alert_level?.label)}</div>`
        : '';

      if (inc.status === 'PAUSED_BY_OVERRIDE') {
          c = '#E65100'; // Override orange
          ringCls = 'opacity-70';
          pausedLabel = '<div style="color:#E65100;font-weight:bold;font-size:10px;letter-spacing:1px;margin-bottom:2px">[PAUSED: PENDING FLEET]</div>';
      }
      // ULTRA mass-casualty gets a thicker dark ring instead of motion.
      const ring = inc.priority === 'ULTRA_PRIORITY' ? '3px solid #11357a' : '2px solid rgba(0,0,0,0.4)';

      const icon = window.L.divIcon({
        className: "", iconSize: [22, 22], iconAnchor: [11, 11],
        html: `<div class="${ringCls}" style="width:18px;height:18px;border-radius:50%;background:${c};border:${ring};">&nbsp;</div>`
      });
      const m = window.L.marker([inc.lat, inc.lon], { icon })
        .addTo(map)
        .bindPopup(`<b>INC #${inc.id}</b><br>${bandLabel}${pausedLabel}${esc(inc.victim_name || inc.phone)}<br>Emergency: ${esc(inc.emergency_type)}<br>Severity: ${esc(inc.severity)}<br>Victims: ${esc(inc.total_victims)}${inc.env_alert && inc.env_alert.color !== 'Green' ? `<br>District: ${esc(inc.env_alert.district)} (${esc(inc.env_alert.color)} - ${esc(inc.env_alert.category)})` : ''}`);
      markersRef.current.push(m);
    });

    resources.forEach(r => {
      if (!r.lat || !r.lon) return;
      const symbol = r.type === "Hospital" ? "H" : r.type === "Shelter" ? "S" : "F";
      const color = r.status === "Full" ? "#D32F2F" : "#006241";
      const m = window.L.marker([r.lat, r.lon], { icon: mkIcon(color, symbol) })
        .addTo(map).bindPopup(`<b>${r.name}</b><br>Beds: ${r.cap_avail}/${r.cap_total}`);
      markersRef.current.push(m);
    });

    rescueUnits.forEach(u => {
      if (!u.base_lat || !u.base_lon) return;
      const symbol = u.unit_type.includes("Fire") ? "F" : u.unit_type.includes("Fishermen") ? "B"
        : u.unit_type.includes("NDRF") ? "N" : u.unit_type.includes("Navy") ? "A" : "M";
      const color = u.status === "Deployed" ? "#E65100" : u.status === "Returning" ? "#F57F17" : "#11357a";
      const m = window.L.marker([u.base_lat, u.base_lon], { icon: mkIcon(color, symbol) })
        .addTo(map).bindPopup(`<b>${u.name}</b><br>Status: ${u.status}`);
      markersRef.current.push(m);
    });
  }, [incidents, resources, rescueUnits, mapReady]);

  return (
    <div className="relative">
      <div ref={mapRef} className="h-[420px] rounded-none border border-[#c8d2de] z-10" />
      <div className="absolute top-3 right-3 bg-white border border-[#aab6c4] rounded-none p-2.5 z-[1000] text-[10px] space-y-1 text-[#54606e]">
        <div className="text-[#1f2733] uppercase tracking-wider font-bold mb-0.5 text-[9px]">IMD / KSDMA Alert</div>
        <div className="flex items-center gap-1.5"><span style={{background:ALERT_HEX.Red}} className="w-2.5 h-2.5 rounded-full inline-block" /> Red - Warning</div>
        <div className="flex items-center gap-1.5"><span style={{background:ALERT_HEX.Orange}} className="w-2.5 h-2.5 rounded-full inline-block" /> Orange - Alert</div>
        <div className="flex items-center gap-1.5"><span style={{background:ALERT_HEX.Yellow}} className="w-2.5 h-2.5 rounded-full inline-block" /> Yellow - Watch</div>
        <div className="flex items-center gap-1.5"><span style={{background:ALERT_HEX.Green}} className="w-2.5 h-2.5 rounded-full inline-block" /> Green - No Warning</div>
        <div className="border-t border-[#c8d2de] mt-1.5 pt-1.5 text-[#1f2733]">Hospital / Shelter (H / S)</div>
        <div className="text-[#11357a]">Rescue Unit (Avail) / <span className="text-[#E65100]">Deployed</span></div>
      </div>
    </div>
  );
}

// ── IMD/KSDMA alert-band summary strip ────────────────────────────────────────
function AlertBandSummary({ incidents }) {
  const active = incidents.filter(i => i.status !== "Resolved");
  const counts = { Red: 0, Orange: 0, Yellow: 0, Green: 0 };
  active.forEach(i => {
    const c = i.alert_level?.color;
    if (counts[c] != null) counts[c] += 1;
  });
  return (
    <div className="grid grid-cols-2 sm:grid-cols-4 gap-px bg-[#c8d2de] border border-[#c8d2de] mb-4">
      {["Red", "Orange", "Yellow", "Green"].map(c => (
        <div key={c} className="flex items-center gap-3 bg-white px-4 py-3 border-l-[3px]" style={{ borderLeftColor: ALERT_HEX[c] }}>
          <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ background: ALERT_HEX[c] }} />
          <div className="leading-tight">
            <div className="text-2xl font-mono font-bold" style={{ color: ALERT_HEX[c] }}>{counts[c]}</div>
            <div className="text-[10px] text-[#54606e] uppercase tracking-wider">{c} &middot; {ALERT_META[c]}</div>
          </div>
        </div>
      ))}
    </div>
  );
}

// ── KSDMA environmental warning board (Step 3) ────────────────────────────────
function EnvAlertBoard({ board }) {
  if (!board?.districts?.length) return null;
  const worstCat = (d) => {
    const e = Object.entries(d.board || {}).find(([, v]) => v === d.color);
    return e ? e[0].replace(/_/g, " ") : "";
  };
  return (
    <div className="gov-panel p-4 mb-4">
      <div className="flex items-baseline justify-between mb-3 border-b border-[#c8d2de] pb-2">
        <h3 className="text-xs font-bold text-[#11357a] uppercase tracking-widest">Environmental Warnings &middot; KSDMA</h3>
        <span className="text-[9px] text-[#7a8694] uppercase tracking-wider">
          {board.source === "modelled" ? "Modelled snapshot" : "Live"} &middot; {board.updated}
        </span>
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-7 gap-px bg-[#c8d2de] border border-[#c8d2de]">
        {board.districts.map((d) => (
          <div key={d.district} className="flex items-center gap-2 px-2.5 py-1.5 bg-white">
            <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ background: ALERT_HEX[d.color] }} />
            <div className="leading-tight min-w-0">
              <div className="text-[11px] font-semibold text-[#1f2733] truncate">{d.district}</div>
              <div className="text-[9px] text-[#54606e] uppercase tracking-wider">
                {d.color}{d.color !== "Green" ? ` · ${worstCat(d)}` : ""}
              </div>
            </div>
          </div>
        ))}
      </div>
      <div className="text-[9px] text-[#7a8694] mt-2 italic">{board.note}</div>
    </div>
  );
}

function ThoughtTrace({ incidentId, events, autoStart }) {
  const [lines, setLines] = useState([]);
  const [active, setActive] = useState(false);
  const termRef = useRef(null);
  const esRef = useRef(null);

  const startStream = useCallback(() => {
    if (!incidentId) return;
    if (esRef.current) { esRef.current.close(); }
    setLines([]);
    setActive(true);
    const es = new EventSource(`${API}/stream/${incidentId}`);
    esRef.current = es;
    es.onmessage = (e) => {
      const data = JSON.parse(e.data);
      setLines(prev => [...prev, data.message]);
      if (data.message === "[STREAM_END]") { es.close(); esRef.current = null; setActive(false); }
    };
    es.onerror = () => { es.close(); esRef.current = null; setActive(false); };
  }, [incidentId]);

  useEffect(() => {
    let timer = null;
    if (autoStart && incidentId) timer = setTimeout(startStream, 0);
    return () => {
      if (timer) clearTimeout(timer);
      if (esRef.current) { esRef.current.close(); esRef.current = null; }
    };
  }, [autoStart, incidentId, startStream]);

  useEffect(() => {
    if (termRef.current) termRef.current.scrollTop = termRef.current.scrollHeight;
  }, [lines, events]);

  const getLogColor = (l) => {
    if(l.startsWith("[Comm")) return "text-[#11357a]";
    if(l.startsWith("[Stra")) return "text-[#7B1FA2]";
    if(l.startsWith("[Loca") || l.startsWith("[Liaison]")) return "text-[#006241]";
    if(l.startsWith("[Oper")) return "text-[#F57F17]";
    if(l.startsWith("[Priority Engine]")) return "text-[#D32F2F] font-bold";
    if(l.startsWith("[Min-Cost")) return "text-[#11357a] bg-[#11357a]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[Fleet Gate]")) return "text-[#E65100] font-bold";
    if(l.startsWith("[Override]")) return "text-[#E65100] bg-[#E65100]/8 inline p-1 rounded font-bold";
    if(l.includes("[OVERRIDE_PAUSE]"))  return "text-[#E65100] bg-[#E65100]/8 inline p-1 rounded font-bold";
    if(l.includes("[OVERRIDE_RESUME]")) return "text-[#006241] bg-[#006241]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[Admission Paused]")) return "text-[#E65100] bg-[#E65100]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[Admission]")) return "text-[#7B1FA2]";
    if(l.startsWith("[Shelter Fallback]")) return "text-[#F57F17] bg-[#F57F17]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[DONE]") || l.startsWith("[Rescue Complete]") || l.startsWith("[Admission Complete]")) return "text-[#006241] bg-[#006241]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[ERROR]") || l.startsWith("[WARNING]") || l.startsWith("[CRITICAL]")) return "text-[#D32F2F] bg-[#D32F2F]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[Audit]")) return "text-[#7a8694] italic";
    return "text-[#54606e]";
  };

  return (
    <div className="flex flex-col h-full">
      <div className="flex gap-3 mb-3">
        <button onClick={startStream} disabled={!incidentId} className="btn-success">
          Live Stream #{incidentId || "?"}
        </button>
        {active && <span className="text-[#006241] text-xs self-center font-bold tracking-widest uppercase flex items-center gap-1.5"><span className="w-2 h-2 rounded-full bg-[#006241] inline-block" />Streaming Model Thoughts</span>}
      </div>
      <div ref={termRef} className="bg-[#f3f6fa] border border-[#c8d2de] rounded-none p-4 flex-1 min-h-[300px] overflow-y-auto font-mono text-xs relative space-y-4">
        <div>
          <div className="text-[#7a8694] uppercase mb-2 border-b border-[#c8d2de] pb-1">AI Execution Trace</div>
          {lines.length === 0 ? <span className="text-[#CED4DA] italic">» Awaiting multi-agent consensus...</span> :
          lines.map((l, i) => (
            <div key={i} className={`mb-1.5 leading-relaxed tracking-wide ${getLogColor(l)}`}>
              <span className="text-[#CED4DA] mr-2">{String(i + 1).padStart(2, "0")}</span>{l}
            </div>
          ))}
        </div>
        <div>
          <div className="text-[#7a8694] uppercase mb-2 border-b border-[#c8d2de] pb-1 mt-4">System Event Log</div>
          {events.length === 0 ? <span className="text-[#CED4DA] italic">» No events yet...</span> :
          events.map((e, i) => (
            <div key={i} className="mb-1.5 leading-relaxed tracking-wide text-[#1A1A2E]">
              <span className="text-[#7a8694] mr-2">[{new Date(e.timestamp).toLocaleTimeString()}]</span>
              <span className="text-[#E65100] mr-2">[{e.event_type}]</span>
              {e.message}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

// ── Notification Toast ────────────────────────────────────────────────────────
function NotificationToast({ notification, onDismiss }) {
  if (!notification) return null;
  return (
    <div className="notification-toast">
      <div className="flex items-start gap-3">
        <div className="text-[10px] font-bold text-white bg-[#c1121f] px-2 py-1 tracking-widest self-start">SOS</div>
        <div className="flex-1">
          <div className="text-[10px] text-[#11357a] uppercase tracking-widest font-bold mb-2">NEW SOS INCIDENT</div>
          <div className="text-sm text-[#1A1A2E] space-y-1">
            <div>Victims needing Shelter: <span className="text-[#11357a] font-bold">{notification.shelter_needed}</span></div>
            <div>Victims requiring Medical Attention: <span className="text-[#D32F2F] font-bold">{notification.medical_needed}</span></div>
          </div>
          <div className="text-[10px] text-[#7a8694] mt-2 font-mono">
            Incident #{notification.latest_incident_id} • {notification.latest_timestamp}
          </div>
        </div>
        <button onClick={onDismiss} className="text-[#7a8694] hover:text-[#1A1A2E] text-lg transition-colors">×</button>
      </div>
    </div>
  );
}

function GovFooter() {
  return (
    <footer className="bg-[#E9ECEF] border-t-2 border-[#FFD700] mt-8">
      <div className="max-w-[1600px] mx-auto px-6 py-10 grid grid-cols-1 md:grid-cols-3 gap-8 text-sm">
        <div>
          <h3 className="text-[#11357a] font-bold text-sm uppercase tracking-wider mb-3">Kerala Flood Rescue Portal</h3>
          <ul className="space-y-2 text-[#54606e]">
            <li><span className="font-semibold text-[#1A1A2E]">Legal Compliance:</span> Operating under DM Act 2005, Sec 30, 34, & 38</li>
            <li><span className="font-semibold text-[#1A1A2E]">Data Policy:</span> Aadhaar-based tracking for life-safety only</li>
            <li><span className="font-semibold text-[#1A1A2E]">Incorruptibility:</span> Automated triage removes human bias from resource allocation</li>
          </ul>
        </div>
        <div>
          <h3 className="text-[#11357a] font-bold text-sm uppercase tracking-wider mb-3">Resources & Links</h3>
          <ul className="space-y-2">
            <li><a href="https://sdma.kerala.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#11357a] hover:underline">KSDMA Official Portal</a></li>
            <li><a href="https://sachet.ndma.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#11357a] hover:underline">NDMA Sachet Alerts</a></li>
            <li><a href="https://www.kseb.in/" target="_blank" rel="noopener noreferrer" className="text-[#11357a] hover:underline">KSEB Safety Manual</a></li>
            <li><a href="https://ffs.india-water.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#11357a] hover:underline">CWC Flood Forecasting</a></li>
          </ul>
        </div>
        <div>
          <h3 className="text-[#11357a] font-bold text-sm uppercase tracking-wider mb-3">Contact & Help</h3>
          <ul className="space-y-2 text-[#54606e]">
            <li><span className="font-semibold text-[#1A1A2E]">State EOC:</span> 1070 &nbsp;|&nbsp; <span className="font-semibold text-[#1A1A2E]">District EOC:</span> 1077</li>
            <li><span className="font-semibold text-[#1A1A2E]">Police:</span> 100 &nbsp;|&nbsp; <span className="font-semibold text-[#1A1A2E]">Fire & Rescue:</span> 101</li>
            <li><span className="font-semibold text-[#1A1A2E]">System Admin:</span> <a href="mailto:dev.grace@sentinel.in" className="text-[#11357a]">dev.grace@sentinel.in</a></li>
          </ul>
        </div>
      </div>
      <div className="border-t border-[#c8d2de] text-center py-3 text-[11px] text-[#7a8694]">
        © 2025 Kerala Flood Rescue Portal, Kerala State Disaster Management Authority &nbsp;|&nbsp; DM Act 2005 Compliant
      </div>
    </footer>
  );
}

// ── GIGW top utility bar: text-size controls + language toggle ────────────────
function GovUtilityBar({ lang, setLang }) {
  const [scale, setScale] = useState(1);
  useEffect(() => {
    document.documentElement.style.fontSize = `${Math.round(scale * 100)}%`;
    return () => { document.documentElement.style.fontSize = ""; };
  }, [scale]);
  const clamp = (s) => Math.min(1.25, Math.max(0.875, +s.toFixed(3)));
  const sizeBtn = "w-6 h-5 leading-none border border-white/30 hover:bg-white/15 transition-colors";
  return (
    <div className="bg-[#11357a] text-white text-[11px]">
      <div className="max-w-[1600px] mx-auto px-6 h-8 flex items-center gap-3">
        <span className="hidden sm:inline tracking-wide text-white/85">GOVERNMENT OF KERALA</span>
        <span className="hidden md:inline text-white/40">|</span>
        <span className="hidden md:inline text-white/70">State Disaster Management Authority</span>
        <div className="ml-auto flex items-center gap-3">
          <div className="flex items-center gap-1" role="group" aria-label="Adjust text size">
            <button onClick={() => setScale((s) => clamp(s - 0.125))} className={sizeBtn} aria-label="Decrease text size">A-</button>
            <button onClick={() => setScale(1)} className={sizeBtn} aria-label="Reset text size">A</button>
            <button onClick={() => setScale((s) => clamp(s + 0.125))} className={sizeBtn} aria-label="Increase text size">A+</button>
          </div>
          <span className="text-white/40">|</span>
          <div className="flex items-center gap-1.5" role="group" aria-label="Language">
            <button onClick={() => setLang("en")} className={lang === "en" ? "font-bold underline underline-offset-2" : "text-white/70 hover:text-white"}>English</button>
            <span className="text-white/40">/</span>
            <button onClick={() => setLang("ml")} lang="ml" className={lang === "ml" ? "font-bold underline underline-offset-2" : "text-white/70 hover:text-white"}>മലയാളം</button>
          </div>
        </div>
      </div>
    </div>
  );
}

const HEADER_TITLE = {
  en: { title: "KERALA FLOOD RESCUE PORTAL", sub: "Emergency Control Dashboard · Government of Kerala · കേരള സർക്കാർ" },
  ml: { title: "കേരള പ്രളയ രക്ഷാ പോർട്ടൽ", sub: "എമർജൻസി കൺട്രോൾ ഡാഷ്ബോർഡ് · കേരള സർക്കാർ · Government of Kerala" },
};

export default function AdminPage() {
  const [tab, setTab] = useState("map");
  const [lang, setLang] = useState("en");
  const [incidents, setIncidents] = useState([]);
  const [resources, setResources] = useState([]);
  const [audit, setAudit] = useState([]);
  const [rescueUnits, setRescueUnits] = useState([]);
  const [victims, setVictims] = useState([]);
  const [events, setEvents] = useState([]);
  const [envAlerts, setEnvAlerts] = useState(null);

  const [streamId, setStreamId] = useState("");
  const [online, setOnline] = useState(false);
  const [autoStartStream] = useState(false);
  const [clock, setClock] = useState(new Date());

  // Notification state
  const [notification, setNotification] = useState(null);
  const [lastSeenIncidentId, setLastSeenIncidentId] = useState(null);

  // Expanded audit rows (for model transparency)
  const [expandedAudit, setExpandedAudit] = useState(new Set());

  // Real-time clock
  useEffect(() => {
    const iv = setInterval(() => setClock(new Date()), 1000);
    return () => clearInterval(iv);
  }, []);

  const fetchEvents = useCallback(async (id) => {
    if (!id) return;
    const { error, data } = await apiFetch(`/dispatch-events/${id}`);
    if (!error) setEvents(data);
  }, []);

  useEffect(() => {
    if (tab === "trace" && streamId) {
      const run = () => fetchEvents(streamId);
      const t = setTimeout(run, 0);
      const i = setInterval(run, 3000);
      return () => {
        clearTimeout(t);
        clearInterval(i);
      };
    }
  }, [tab, streamId, fetchEvents]);

  const refreshData = useCallback(async () => {
    const h = await apiFetch("/health");
    if (!h.error) {
      setOnline(true);
      const [inc, res, aud, un, vic, env] = await Promise.all([
        apiFetch("/incidents"), apiFetch("/resources"), apiFetch("/audit"),
        apiFetch("/rescue-units"), apiFetch("/victims"), apiFetch("/env-alerts")
      ]);
      if (!inc.error) setIncidents(inc.data);
      if (!res.error) setResources(res.data);
      if (!aud.error) setAudit(aud.data);
      if (!un.error) setRescueUnits(un.data);
      if (!vic.error) setVictims(vic.data);
      if (!env.error) setEnvAlerts(env.data);
    } else {
      setOnline(false);
    }
  }, []);

  // Poll for notifications
  useEffect(() => {
    const checkNotifications = async () => {
      const { error, data } = await apiFetch("/notifications/latest");
      if (!error && data.latest_incident_id && data.latest_incident_id !== lastSeenIncidentId) {
        setNotification(data);
        setLastSeenIncidentId(data.latest_incident_id);
      }
    };
    checkNotifications();
    const iv = setInterval(checkNotifications, 3000);
    return () => clearInterval(iv);
  }, [lastSeenIncidentId]);

  useEffect(() => {
    if (!document.getElementById("leaflet-css")) {
      const link = document.createElement("link"); link.id = "leaflet-css"; link.rel = "stylesheet"; link.href = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css"; document.head.appendChild(link);
    }
    if (!window.L) {
      const s = document.createElement("script"); s.src = "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js"; document.head.appendChild(s);
    }
  }, []);

  useEffect(() => {
    const t = setTimeout(refreshData, 0);
    const iv = setInterval(refreshData, 5000);
    return () => {
      clearTimeout(t);
      clearInterval(iv);
    };
  }, [refreshData]);

  const TABS = [
    { id: "map", label: "Live Map" },
    { id: "fleet", label: "Rescue Fleet" },
    { id: "victims", label: "Victim Tracker" },
    { id: "resources", label: "Resources" },
    { id: "audit", label: "AI Ledger" },
    { id: "trace", label: "Incident Trace" },
  ];

  const toggleAuditExpand = (id) => {
    setExpandedAudit(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <div className="min-h-screen relative bg-[var(--bg-light)] text-[#1f2733] flex flex-col">
      <a href="#main-content" className="skip-link">Skip to main content</a>

      {/* Notification Toast */}
      <NotificationToast
        notification={notification}
        onDismiss={() => setNotification(null)}
      />

      {/* India tricolor + GIGW utility bar */}
      <div className="gov-tricolor" />
      <GovUtilityBar lang={lang} setLang={setLang} />

      {/* Header */}
      <header className="bg-white border-b-2 border-[#11357a] py-3 px-6 sticky top-0 z-[5000]">
        <div className="max-w-[1600px] mx-auto flex items-center gap-4">
          <img src="/emblem-india.png" alt="National Emblem of India" className="h-12 w-auto object-contain" />
          <img src="/azadi-logo.png" alt="Azadi Ka Amrit Mahotsav" className="h-14 w-auto object-contain hidden sm:block" />
          <div className="border-l border-[#c8d2de] pl-4 ml-1">
            <h1 className="text-xl font-bold tracking-wide text-[#11357a]" lang={lang}>{HEADER_TITLE[lang].title}</h1>
            <div className="text-[10px] text-[#54606e] tracking-[0.1em] mt-0.5" lang={lang}>{HEADER_TITLE[lang].sub}</div>
          </div>
          <div className="ml-auto flex items-center gap-6">
            <img src="/ksdma-logo.png" alt="KSDMA" className="h-14 w-auto object-contain hidden md:block" />
            <div className="text-right hidden sm:block">
              <div className="text-xs font-mono text-[#11357a] font-bold">{clock.toLocaleTimeString()}</div>
              <div className="text-[9px] text-[#7a8694]">{clock.toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })}</div>
            </div>
            <a href="/sos" className="text-[10px] text-[#c1121f] hover:text-white hover:bg-[#c1121f] uppercase tracking-widest transition-colors font-bold border border-[#c1121f]/50 px-3 py-1.5">
              SOS Page
            </a>
            <div className={`text-[10px] uppercase font-bold tracking-widest flex items-center gap-2 ${online ? "text-[#006241]" : "text-[#c1121f]"}`}>
              <span className={`w-2 h-2 rounded-full ${online ? "bg-[#006241]" : "bg-[#c1121f]"}`}></span>
              {online ? "BACKEND LIVE" : "DISCONNECTED"}
            </div>
          </div>
        </div>
      </header>

      <main id="main-content" className="p-6 max-w-[1600px] mx-auto flex-1 w-full">
        <div className="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
          <StatCard label="Active Incidents" value={incidents.filter(i=>i.status!=="Resolved").length} borderColorCls="border-l-[#D32F2F]" textCls="text-[#D32F2F]" />
          <StatCard label="Fleet Deployment" value={`${rescueUnits.filter(u=>u.status==='Deployed').length}/${rescueUnits.length}`} sub="Units active in field" borderColorCls="border-l-[#E65100]" textCls="text-[#E65100]" />
          <StatCard label="Victims Managed" value={victims.length} sub="Evacuated / Placed" borderColorCls="border-l-[#11357a]" textCls="text-[#11357a]" />
          <StatCard label="Available Beds" value={resources.reduce((s, r)=>s+r.cap_avail, 0)} sub="All resources" borderColorCls="border-l-[#006241]" textCls="text-[#006241]" />
        </div>

        <div className="flex flex-wrap mb-6 bg-white border border-[#c8d2de]">
          {TABS.map(t => (
            <button key={t.id} onClick={() => setTab(t.id)} className={`px-5 py-2.5 text-xs font-bold tracking-wider uppercase transition-colors border-r border-[#c8d2de] ${tab === t.id ? 'bg-[#11357a] text-white' : 'text-[#54606e] hover:bg-[#eef1f6] hover:text-[#11357a]'}`}>
              {t.label}
            </button>
          ))}
        </div>

        {tab === "map" && (
          <div className="gov-card p-6">
            <h2 className="text-sm font-bold text-[#54606e] tracking-widest uppercase mb-4 border-b border-[#c8d2de] pb-2">Live Incident Map</h2>
            <AlertBandSummary incidents={incidents} />
            <EnvAlertBoard board={envAlerts} />
            <LeafletMap incidents={incidents} resources={resources} rescueUnits={rescueUnits} />
          </div>
        )}

        {tab === "fleet" && (
          <div className="gov-card p-6">
            <h2 className="text-sm font-bold text-[#54606e] tracking-widest uppercase mb-4 border-b border-[#c8d2de] pb-2">Live Rescue Fleet Status</h2>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {["Fire_Rescue", "Fishermen", "NDRF", "IAF_Navy", "Army"].map(type => (
                <div key={type} className="bg-white border border-[#c8d2de] rounded-none p-4">
                  <h3 className="text-[#11357a] font-bold uppercase tracking-widest text-xs mb-3 border-b border-[#c8d2de] pb-2">{type.replace('_',' ')}</h3>
                  <div className="space-y-2">
                    {rescueUnits.filter(u=>u.unit_type===type).map(u => (
                      <div key={u.id} className="flex items-center justify-between p-2 bg-[#f3f6fa] border border-[#c8d2de] hover:bg-white transition-colors">
                        <div>
                          <div className="text-sm text-[#1A1A2E] font-semibold">{u.name} <span className="text-[10px] text-[#7a8694] font-mono font-normal ml-2">({u.boat_type})</span></div>
                          <div className="text-[10px] text-[#54606e] font-mono mt-0.5">Sorties: {u.sorties_completed} | Cap: {u.victim_capacity} victims</div>
                        </div>
                        <div className="text-right">
                          <div className={`text-[10px] uppercase font-bold tracking-widest ${u.status==='Available'?'text-[#006241]':u.status==='Deployed'?'text-[#E65100]':'text-[#F57F17]'}`}>
                            {u.status}
                          </div>
                          {u.current_incident_id && <div className="text-[10px] text-[#7a8694] font-mono mt-0.5">INC #{u.current_incident_id}</div>}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {tab === "victims" && (
          <div className="gov-card p-6">
            <h2 className="text-sm font-bold text-[#54606e] tracking-widest uppercase mb-4 border-b border-[#c8d2de] pb-2">Victim Manifest: Individual Tracking</h2>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs font-sans">
                <thead className="text-[#7a8694] border-b border-[#c8d2de] font-mono uppercase tracking-wider text-[10px]">
                  <tr>
                    <th className="p-3">Incident</th>
                    <th className="p-3">Victim Name</th>
                    <th className="p-3">Aadhaar ID</th>
                    <th className="p-3">Gender</th>
                    <th className="p-3">Severity</th>
                    <th className="p-3">Needs</th>
                    <th className="p-3">Status</th>
                    <th className="p-3">Allotted Destination</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#F0F2F5]">
                  {victims.slice(0, 50).map(v => (
                    <tr key={v.id} className="hover:bg-[#F8F9FA] transition-colors">
                      <td className="p-3 text-[#11357a] font-mono font-bold">#{v.incident_id}</td>
                      <td className="p-3 text-[#1A1A2E] font-medium">{v.name}</td>
                      <td className="p-3 text-[#54606e] font-mono text-[10px]">{v.aadhar_id_masked || maskAadhaar(v.aadhar_id)}</td>
                      <td className="p-3 text-[#54606e]">{v.gender}</td>
                      <td className="p-3"><span className={`px-2 py-0.5 rounded text-[9px] uppercase tracking-wider border ${SEVERITY_COLOR[v.severity]}`}>{v.severity}</span></td>
                      <td className="p-3 text-[#54606e] text-[10px]">
                        {v.needs_medical ? <span className="mr-2 border border-[#D32F2F] text-[#D32F2F] px-1 rounded">Medical</span> : ''}
                        {v.is_lgbtq ? <span className="mr-2 border border-[#7B1FA2] text-[#7B1FA2] px-1 rounded">LGBTQ+</span> : ''}
                        {v.is_disability ? <span className="border border-[#F57F17] text-[#F57F17] px-1 rounded">Disability</span> : ''}
                      </td>
                      <td className="p-3">
                        <span className={`font-bold text-[10px] uppercase ${
                          v.status==='Reported' ? 'text-[#D32F2F]' :
                          v.status==='In_Transit' ? 'text-[#F57F17]' :
                          v.status==='Evacuated' ? 'text-[#E65100]' :
                          v.status==='Deferred' ? 'text-[#D32F2F]' :
                          'text-[#006241]'
                        }`}>{v.status === 'Deferred' ? 'DEFERRED' : v.status}</span>
                      </td>
                      <td className="p-3 text-[#006241] font-mono">
                        {v.placed_at_name ? v.placed_at_name : <span className="text-[#aab6c4]">Not placed</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {tab === "audit" && (
          <div className="gov-card p-6">
            <h2 className="text-sm font-bold text-[#54606e] tracking-widest uppercase mb-4 border-b border-[#c8d2de] pb-2">AI Transparency Ledger</h2>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs font-sans">
                <thead className="text-[#7a8694] border-b border-[#c8d2de] font-mono uppercase tracking-wider text-[10px]">
                  <tr>
                    <th className="p-3 whitespace-nowrap">Incident</th>
                    <th className="p-3">Aadhaar</th>
                    <th className="p-3">Agent</th>
                    <th className="p-3">Decision</th>
                    <th className="p-3">Reasoning</th>
                    <th className="p-3 hidden md:table-cell">Legal Basis</th>
                    <th className="p-3 hidden lg:table-cell">Fleet Check</th>
                    <th className="p-3">Thought</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#F0F2F5]">
                  {audit.map(log => (
                    <Fragment key={log.id}>
                      <tr className="hover:bg-[#F8F9FA] transition duration-150">
                        <td className="p-3 font-mono text-[#11357a] font-bold cursor-pointer hover:underline" onClick={() => {setStreamId(log.incident_id); setTab("trace");}}>#{log.incident_id}</td>
                        <td className="p-3 text-[#54606e] font-mono text-[10px]">{maskAadhaar(log.aadhar_id)}</td>
                        <td className="p-3 font-semibold text-[#1A1A2E]">{log.agent}</td>
                        <td className="p-3"><span className={`px-2 py-1 rounded text-[10px] font-bold border ${DECISION_COLOR[log.decision]}`}>{log.decision}</span></td>
                        <td className="p-3 text-[#54606e] max-w-sm leading-relaxed">{log.reasoning?.slice(0, 120)}{log.reasoning?.length > 120 ? '...' : ''}</td>
                        <td className="p-3 text-[#7a8694] hidden md:table-cell text-[10px] italic">{log.citation || "-"}</td>
                        <td className="p-3 text-[#E65100] hidden lg:table-cell text-[10px] font-mono">{log.fleet_check || "-"}</td>
                        <td className="p-3">
                          <button
                            onClick={() => toggleAuditExpand(log.id)}
                            className="text-[10px] text-[#11357a] hover:text-white hover:bg-[#11357a] border border-[#11357a]/30 px-2 py-1 rounded transition-colors"
                          >
                            {expandedAudit.has(log.id) ? "▼ Hide" : "▶ Show"}
                          </button>
                        </td>
                      </tr>
                      {expandedAudit.has(log.id) && (
                        <tr key={`${log.id}-detail`}>
                          <td colSpan={8} className="p-4 bg-[#F8F9FA] border-l-3 border-[#11357a]">
                            <div className="space-y-2 text-xs">
                              <div className="text-[10px] text-[#11357a] uppercase tracking-widest font-bold mb-2">
                                Model Reasoning & Consensus
                              </div>
                              <div className="text-[#1A1A2E] leading-relaxed whitespace-pre-wrap">{log.reasoning}</div>
                              {log.consensus_score != null && (
                                <div className="mt-2 text-[#F57F17]">
                                  Consensus Score: <span className="font-bold">{log.consensus_score}</span>/150
                                </div>
                              )}
                              {log.fleet_check && (
                                <div className="mt-2 text-[#E65100]">
                                  Fleet Availability: <span className="font-mono">{log.fleet_check}</span>
                                </div>
                              )}
                              {log.citation && (
                                <div className="mt-2 text-[#7a8694] italic">
                                  Legal: {log.citation}
                                </div>
                              )}
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {tab === "trace" && (
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 h-[600px]">
            <div className="lg:col-span-3 gov-card p-6 flex flex-col h-full">
              <div className="flex items-center justify-between mb-4 border-b border-[#c8d2de] pb-2">
                <h2 className="text-sm font-bold text-[#54606e] tracking-widest uppercase">Agent Thought Stream & System Timeline</h2>
                <div className="flex items-center gap-4">
                  <span className="text-xs text-[#7a8694] font-mono">INCIDENT ID:</span>
                  <input type="number" value={streamId} onChange={e => setStreamId(e.target.value)} className="input-field w-24 text-center" placeholder="ID" />
                </div>
              </div>
              <div className="flex-1 min-h-0">
                <ThoughtTrace incidentId={streamId} events={events} autoStart={autoStartStream} />
              </div>
            </div>
          </div>
        )}

        {tab === "resources" && (
          <div className="gov-card p-6">
            <h2 className="text-sm font-bold text-[#54606e] tracking-widest uppercase mb-4 border-b border-[#c8d2de] pb-2">Resource Capacity Network</h2>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
              {resources.map(r => (
                <div key={r.id} className="bg-white border border-[#c8d2de] rounded-none p-4 hover:border-[#11357a] transition-colors">
                  <div className="flex justify-between items-start mb-2">
                    <div>
                      <div className="font-semibold text-xs text-[#1A1A2E]">{r.name}</div>
                      <div className="text-[10px] text-[#7a8694] font-mono mt-1">{r.type} {r.type==='Shelter' ? `[${r.shelter_type}]` : ''}</div>
                    </div>
                    <div className={`text-[9px] px-2 py-0.5 rounded border uppercase font-bold tracking-widest flex-shrink-0 ${r.status === "Active" ? "text-[#006241] border-[#006241]/30 bg-[#006241]/8" : "text-[#D32F2F] border-[#D32F2F]/30 bg-[#D32F2F]/8"}`}>
                      {r.status}
                    </div>
                  </div>
                  <CapBar avail={r.cap_avail} total={r.cap_total} inclusive={r.inclusive} />
                </div>
              ))}
            </div>
          </div>
        )}
      </main>

      {/* Footer */}
      <GovFooter />
    </div>
  );
}
