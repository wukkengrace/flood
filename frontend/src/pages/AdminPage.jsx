import { useState, useEffect, useRef, useCallback } from "react";
import { apiFetch, maskAadhaar, SEVERITY_COLOR, DECISION_COLOR, FLOOD_LABELS, API } from "../api";

const FLOOD_COLORS = {
  1: "#1A237E", 2: "#F57F17", 3: "#E65100", 4: "#D32F2F", 5: "#8B0000", 0: "#006241",
};

function StatCard({ label, value, sub, borderColorCls, textCls }) {
  return (
    <div className={`bg-white rounded-xl border border-[#DEE2E6] p-5 relative border-l-[3px] shadow-[0_4px_20px_rgba(0,0,0,0.05)] ${borderColorCls}`}>
      <div className="text-[10px] text-[#8C919A] uppercase tracking-widest mb-1">{label}</div>
      <div className={`text-3xl font-mono font-bold ${textCls}`}>{value}</div>
      {sub && <div className="text-[11px] text-[#5A6070] mt-2">{sub}</div>}
    </div>
  );
}

function CapBar({ avail, total, inclusive }) {
  const pct = total > 0 ? (avail / total) * 100 : 0;
  const color = pct > 30 ? "bg-[#006241]" : pct > 10 ? "bg-[#F57F17]" : "bg-[#D32F2F]";
  return (
    <div className="mt-3">
      <div className="flex justify-between text-[10px] text-[#5A6070] mb-1 font-mono">
        <span>{avail}/{total} OPEN</span>
        {inclusive ? <span className="text-[#7B1FA2]">♿ INCL</span> : null}
      </div>
      <div className="h-1.5 bg-[#E9ECEF] rounded-full overflow-hidden">
        <div className={`h-full ${color} transition-all duration-700 rounded-full`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function LeafletMap({ incidents, resources, rescueUnits }) {
  const mapRef = useRef(null);
  const mapInstance = useRef(null);
  const markersRef = useRef([]);

  useEffect(() => {
    if (mapInstance.current || !mapRef.current) return;
    if (!window.L) return;
    const L = window.L;
    const map = L.map(mapRef.current, { center: [8.5150, 76.9300], zoom: 12 });
    mapInstance.current = map;
    L.tileLayer("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png", {
      attribution: "© OpenStreetMap © CARTO", maxZoom: 18
    }).addTo(map);
  }, []);

  useEffect(() => {
    const map = mapInstance.current;
    if (!map || !window.L) return;
    markersRef.current.forEach(m => map.removeLayer(m));
    markersRef.current = [];

    const mkIcon = (color, symbol, pulse=false) => window.L.divIcon({
      className: "", iconSize: [28, 28], iconAnchor: [14, 14],
      html: `<div class="${pulse ? 'animate-pulse':''}" style="width:28px;height:28px;border-radius:50%;background:${color}15;
            border:2px solid ${color};display:flex;align-items:center;justify-content:center;
            font-size:14px;box-shadow:0 0 8px ${color}44;">${symbol}</div>`
    });

    incidents.forEach(inc => {
      if (!inc.lat || !inc.lon || inc.status === 'Resolved') return;
<<<<<<< HEAD
      
      let c = inc.flood_level > 0 ? FLOOD_COLORS[inc.flood_level] : (inc.severity === 'Critical' ? '#D32F2F' : inc.severity === 'High' ? '#E65100' : inc.severity === 'Medium' ? '#F57F17' : '#006241');
      let animCls = inc.priority === 'ULTRA_PRIORITY' ? 'animate-bounce' : inc.severity === 'Critical' ? 'animate-pulse' : '';
      let pausedLabel = '';
      
      if (inc.status === 'PAUSED_BY_OVERRIDE') {
          c = '#E65100'; // Override orange
          animCls = 'animate-pulse opacity-75';
          pausedLabel = '<div style="color:#E65100;font-weight:bold;font-size:10px;letter-spacing:1px;margin-bottom:2px">[PAUSED: PENDING FLEET]</div>';
      }

      const icon = window.L.divIcon({
        className: "", iconSize: [24, 24], iconAnchor: [12, 12],
        html: `<div class="${animCls}" style="width:20px;height:20px;border-radius:50%;background:${c};
              border:2px solid #fff;box-shadow:0 0 10px ${c}88;">&nbsp;</div>`
      });
      const m = window.L.marker([inc.lat, inc.lon], { icon })
        .addTo(map)
        .bindPopup(`<b>INC #${inc.id}</b><br>${pausedLabel}${inc.victim_name || inc.phone}<br>Emergency: ${inc.emergency_type}<br>Severity: ${inc.severity}<br>Victims: ${inc.total_victims}`);
=======
      const isPaused = inc.status === 'PAUSED_BY_OVERRIDE';
      const c = inc.flood_level > 0 ? FLOOD_COLORS[inc.flood_level] : (inc.severity === 'Critical' ? '#ff2d2d' : inc.severity === 'High' ? '#ff8c00' : inc.severity === 'Medium' ? '#f5c518' : '#00e676');
      const markerColor = isPaused ? '#ff8c00' : c;
      const markerBorder = isPaused ? '#6b7280' : '#fff';
      const animClass = isPaused ? 'animate-pulse'
        : inc.priority === 'ULTRA_PRIORITY' ? 'animate-bounce'
        : inc.severity === 'Critical' ? 'animate-pulse' : '';
      const icon = window.L.divIcon({
        className: "", iconSize: [24, 24], iconAnchor: [12, 12],
        html: `<div class="${animClass}" style="width:20px;height:20px;border-radius:50%;background:${markerColor};
              border:2px solid ${markerBorder};box-shadow:0 0 12px ${markerColor};">&nbsp;</div>`
      });
      const m = window.L.marker([inc.lat, inc.lon], { icon })
        .addTo(map)
        .bindPopup(`<b>INC #${inc.id}</b>${isPaused ? ' ⏸ <b style="color:#ff8c00">PAUSED</b>' : ''}<br>${inc.victim_name || inc.phone}<br>Emergency: ${inc.emergency_type}<br>Severity: ${inc.severity}<br>Victims: ${inc.total_victims}<br>Status: ${inc.status}`);
>>>>>>> origin/main
      markersRef.current.push(m);
    });

    resources.forEach(r => {
      if (!r.lat || !r.lon) return;
      const symbol = r.type === "Hospital" ? "🏥" : r.type === "Shelter" ? "⛺" : "🚒";
      const color = r.status === "Full" ? "#D32F2F" : "#006241";
      const m = window.L.marker([r.lat, r.lon], { icon: mkIcon(color, symbol) })
        .addTo(map).bindPopup(`<b>${r.name}</b><br>Beds: ${r.cap_avail}/${r.cap_total}`);
      markersRef.current.push(m);
    });

    rescueUnits.forEach(u => {
      if (!u.base_lat || !u.base_lon) return;
      const symbol = u.unit_type.includes("Fire") ? "🚒" : u.unit_type.includes("Fishermen") ? "🚤" : "🛟";
      const color = u.status === "Deployed" ? "#E65100" : u.status === "Returning" ? "#F57F17" : "#1A237E";
      const m = window.L.marker([u.base_lat, u.base_lon], { icon: mkIcon(color, symbol, u.status !== 'Available') })
        .addTo(map).bindPopup(`<b>${u.name}</b><br>Status: ${u.status}`);
      markersRef.current.push(m);
    });
  }, [incidents, resources, rescueUnits]);

  return (
    <div className="relative">
<<<<<<< HEAD
      <div ref={mapRef} className="h-[420px] rounded-xl border border-[#DEE2E6] shadow-sm z-10" />
      <div className="absolute top-3 right-3 bg-white/95 backdrop-blur border border-[#DEE2E6] rounded-lg p-2 z-[1000] text-[10px] space-y-1 text-[#5A6070] shadow-md">
        <div className="text-[#D32F2F] font-bold">● Incident</div>
        <div className="text-[#006241]">🏥 Hospital / ⛺ Shelter</div>
        <div className="text-[#1A237E]">🚒 Rescue Unit (Avail)</div>
        <div className="text-[#E65100]">🚒 Rescue Unit (Deployed)</div>
        <div className="text-[#E65100]">⏸ Paused (Override)</div>
=======
      <div ref={mapRef} className="h-[420px] rounded-xl border border-[rgba(30,48,80,0.5)] shadow-[0_0_20px_rgba(41,121,255,0.1)] z-10" />
      <div className="absolute top-3 right-3 bg-[rgba(5,12,24,0.85)] backdrop-blur border border-[rgba(30,48,80,0.5)] rounded-lg p-2 z-[1000] text-[10px] space-y-1 text-gray-300 shadow-lg">
        <div className="text-[#ff2d2d] font-bold">● Incident</div>
        <div className="text-[#ff8c00]">⏸ Paused (Override)</div>
        <div className="text-[#00e676]">🏥 Hospital / ⛺ Shelter</div>
        <div className="text-[#2979ff]">🚒 Rescue Unit (Avail)</div>
        <div className="text-[#ff8c00]">🚒 Rescue Unit (Deployed)</div>
>>>>>>> origin/main
      </div>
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
    if (autoStart && incidentId) startStream();
    return () => { if (esRef.current) { esRef.current.close(); esRef.current = null; } };
  }, [autoStart, incidentId]);

  useEffect(() => {
    if (termRef.current) termRef.current.scrollTop = termRef.current.scrollHeight;
  }, [lines, events]);

  const getLogColor = (l) => {
<<<<<<< HEAD
    if(l.startsWith("[Comm")) return "text-[#1A237E]";
    if(l.startsWith("[Stra")) return "text-[#7B1FA2]";
    if(l.startsWith("[Loca") || l.startsWith("[Liaison]")) return "text-[#006241]";
    if(l.startsWith("[Oper")) return "text-[#F57F17]";
    if(l.startsWith("[Priority Engine]")) return "text-[#D32F2F] font-bold";
    if(l.startsWith("[Fleet Gate]")) return "text-[#E65100] font-bold";
    if(l.startsWith("[Override]")) return "text-[#E65100] bg-[#E65100]/8 inline p-1 rounded font-bold";
    if(l.includes("[OVERRIDE_PAUSE]"))  return "text-[#E65100] bg-[#E65100]/8 inline p-1 rounded font-bold";
    if(l.includes("[OVERRIDE_RESUME]")) return "text-[#006241] bg-[#006241]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[Admission]")) return "text-[#7B1FA2]";
    if(l.startsWith("[Shelter Fallback]")) return "text-[#F57F17] bg-[#F57F17]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[DONE]") || l.startsWith("[Rescue Complete]") || l.startsWith("[Admission Complete]")) return "text-[#006241] bg-[#006241]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[ERROR]") || l.startsWith("[WARNING]") || l.startsWith("[CRITICAL]")) return "text-[#D32F2F] bg-[#D32F2F]/8 inline p-1 rounded font-bold";
    if(l.startsWith("[Audit]")) return "text-[#8C919A] italic";
    return "text-[#5A6070]";
=======
    if(l.startsWith("[Comm")) return "text-[#2979ff]";
    if(l.startsWith("[Stra")) return "text-[#bf00ff]";
    if(l.startsWith("[Loca") || l.startsWith("[Liaison]")) return "text-[#00e676]";
    if(l.startsWith("[Oper")) return "text-[#f5c518]";
    if(l.startsWith("[Priority Engine]")) return "text-[#ff2d2d] font-bold";
    if(l.startsWith("[Fleet Gate]")) return "text-[#ff8c00] font-bold";
    if(l.startsWith("[Override]")) return "text-[#ff8c00] bg-[#ff8c00]/10 inline p-1 rounded font-bold";
    if(l.includes("[OVERRIDE_PAUSE]")) return "text-[#ff8c00] bg-[#ff8c00]/10 inline p-1 rounded font-bold";
    if(l.includes("[OVERRIDE_RESUME]")) return "text-[#00e676] bg-[#00e676]/10 inline p-1 rounded font-bold";
    if(l.startsWith("[Admission Paused]")) return "text-[#ff8c00] bg-[#ff8c00]/10 inline p-1 rounded font-bold";
    if(l.startsWith("[Admission]")) return "text-[#bf00ff]";
    if(l.startsWith("[Shelter Fallback]")) return "text-[#f5c518] bg-[#f5c518]/10 inline p-1 rounded font-bold";
    if(l.startsWith("[DONE]") || l.startsWith("[Rescue Complete]") || l.startsWith("[Admission Complete]")) return "text-[#00e676] bg-[#00e676]/10 inline p-1 rounded font-bold";
    if(l.startsWith("[ERROR]") || l.startsWith("[WARNING]") || l.startsWith("[CRITICAL]")) return "text-[#ff2d2d] bg-[#ff2d2d]/10 inline p-1 rounded font-bold";
    if(l.startsWith("[Audit]")) return "text-[#607080] italic";
    return "text-gray-400";
>>>>>>> origin/main
  };

  return (
    <div className="flex flex-col h-full">
      <div className="flex gap-3 mb-3">
        <button onClick={startStream} disabled={!incidentId} className="btn-success">
          ⚡ Live Stream #{incidentId || "?"}
        </button>
        {active && <span className="text-[#006241] text-xs self-center font-bold animate-pulse tracking-widest uppercase">● Streaming Model Thoughts</span>}
      </div>
      <div ref={termRef} className="bg-[#FAFBFC] border border-[#DEE2E6] rounded-xl p-4 flex-1 min-h-[300px] overflow-y-auto font-mono text-xs shadow-inner relative space-y-4">
        <div>
          <div className="text-[#8C919A] uppercase mb-2 border-b border-[#DEE2E6] pb-1">AI Execution Trace</div>
          {lines.length === 0 ? <span className="text-[#CED4DA] italic">» Awaiting multi-agent consensus...</span> :
          lines.map((l, i) => (
            <div key={i} className={`mb-1.5 leading-relaxed tracking-wide ${getLogColor(l)}`}>
              <span className="text-[#CED4DA] mr-2">{String(i + 1).padStart(2, "0")}</span>{l}
            </div>
          ))}
        </div>
        <div>
          <div className="text-[#8C919A] uppercase mb-2 border-b border-[#DEE2E6] pb-1 mt-4">System Event Log</div>
          {events.length === 0 ? <span className="text-[#CED4DA] italic">» No events yet...</span> :
          events.map((e, i) => (
            <div key={i} className="mb-1.5 leading-relaxed tracking-wide text-[#1A1A2E]">
              <span className="text-[#8C919A] mr-2">[{new Date(e.timestamp).toLocaleTimeString()}]</span>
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
        <div className="text-2xl animate-pulse">⚠️</div>
        <div className="flex-1">
          <div className="text-[10px] text-[#1A237E] uppercase tracking-widest font-bold mb-2">NEW SOS INCIDENT</div>
          <div className="text-sm text-[#1A1A2E] space-y-1">
            <div>Victims needing Shelter: <span className="text-[#1A237E] font-bold">{notification.shelter_needed}</span></div>
            <div>Victims requiring Medical Attention: <span className="text-[#D32F2F] font-bold">{notification.medical_needed}</span></div>
          </div>
          <div className="text-[10px] text-[#8C919A] mt-2 font-mono">
            Incident #{notification.latest_incident_id} • {notification.latest_timestamp}
          </div>
        </div>
        <button onClick={onDismiss} className="text-[#8C919A] hover:text-[#1A1A2E] text-lg transition-colors">×</button>
      </div>
    </div>
  );
}

function GovFooter() {
  return (
    <footer className="bg-[#E9ECEF] border-t-2 border-[#FFD700] mt-8">
      <div className="max-w-[1600px] mx-auto px-6 py-10 grid grid-cols-1 md:grid-cols-3 gap-8 text-sm">
        <div>
          <h3 className="text-[#1A237E] font-bold text-sm uppercase tracking-wider mb-3">Kerala Flood Rescue Portal</h3>
          <ul className="space-y-2 text-[#5A6070]">
            <li><span className="font-semibold text-[#1A1A2E]">Legal Compliance:</span> Operating under DM Act 2005, Sec 30, 34, & 38</li>
            <li><span className="font-semibold text-[#1A1A2E]">Data Policy:</span> Aadhaar-based tracking for life-safety only</li>
            <li><span className="font-semibold text-[#1A1A2E]">Incorruptibility:</span> Automated triage removes human bias from resource allocation</li>
          </ul>
        </div>
        <div>
          <h3 className="text-[#1A237E] font-bold text-sm uppercase tracking-wider mb-3">Resources & Links</h3>
          <ul className="space-y-2">
            <li><a href="https://sdma.kerala.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#1A237E] hover:underline">KSDMA Official Portal</a></li>
            <li><a href="https://sachet.ndma.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#1A237E] hover:underline">NDMA Sachet Alerts</a></li>
            <li><a href="https://www.kseb.in/" target="_blank" rel="noopener noreferrer" className="text-[#1A237E] hover:underline">KSEB Safety Manual</a></li>
            <li><a href="https://ffs.india-water.gov.in/" target="_blank" rel="noopener noreferrer" className="text-[#1A237E] hover:underline">CWC Flood Forecasting</a></li>
          </ul>
        </div>
        <div>
          <h3 className="text-[#1A237E] font-bold text-sm uppercase tracking-wider mb-3">Contact & Help</h3>
          <ul className="space-y-2 text-[#5A6070]">
            <li><span className="font-semibold text-[#1A1A2E]">State EOC:</span> 1070 &nbsp;|&nbsp; <span className="font-semibold text-[#1A1A2E]">District EOC:</span> 1077</li>
            <li><span className="font-semibold text-[#1A1A2E]">Police:</span> 100 &nbsp;|&nbsp; <span className="font-semibold text-[#1A1A2E]">Fire & Rescue:</span> 101</li>
            <li><span className="font-semibold text-[#1A1A2E]">System Admin:</span> <a href="mailto:dev.grace@sentinel.in" className="text-[#1A237E]">dev.grace@sentinel.in</a></li>
          </ul>
        </div>
      </div>
      <div className="border-t border-[#DEE2E6] text-center py-3 text-[11px] text-[#8C919A]">
        © 2025 Kerala Flood Rescue Portal — Kerala State Disaster Management Authority &nbsp;|&nbsp; DM Act 2005 Compliant
      </div>
    </footer>
  );
}

export default function AdminPage() {
  const [tab, setTab] = useState("map");
  const [incidents, setIncidents] = useState([]);
  const [resources, setResources] = useState([]);
  const [audit, setAudit] = useState([]);
  const [rescueUnits, setRescueUnits] = useState([]);
  const [victims, setVictims] = useState([]);
  const [events, setEvents] = useState([]);

  const [streamId, setStreamId] = useState("");
  const [online, setOnline] = useState(false);
  const [autoStartStream, setAutoStartStream] = useState(false);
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

  const fetchEvents = async (id) => {
    if (!id) return;
    const { error, data } = await apiFetch(`/dispatch-events/${id}`);
    if (!error) setEvents(data);
  };

  useEffect(() => {
    if (tab === "trace" && streamId) {
      fetchEvents(streamId);
      const i = setInterval(() => fetchEvents(streamId), 3000);
      return () => clearInterval(i);
    }
  }, [tab, streamId]);

  const refreshData = async () => {
    const h = await apiFetch("/health");
    if (!h.error) {
      setOnline(true);
      const [inc, res, aud, un, vic] = await Promise.all([
        apiFetch("/incidents"), apiFetch("/resources"), apiFetch("/audit"),
        apiFetch("/rescue-units"), apiFetch("/victims")
      ]);
      if (!inc.error) setIncidents(inc.data);
      if (!res.error) setResources(res.data);
      if (!aud.error) setAudit(aud.data);
      if (!un.error) setRescueUnits(un.data);
      if (!vic.error) setVictims(vic.data);
    } else {
      setOnline(false);
    }
  };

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
    refreshData();
    const iv = setInterval(refreshData, 5000);
    return () => clearInterval(iv);
  }, []);

  const TABS = [
    { id: "map", label: "🗺 Live Map" },
    { id: "fleet", label: "🚒 Rescue Fleet" },
    { id: "victims", label: "👥 Victim Tracker" },
    { id: "resources", label: "🏥 Resources" },
    { id: "audit", label: "📋 AI Ledger" },
    { id: "trace", label: "🧠 Incident Trace" },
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
    <div className="min-h-screen relative bg-[#F8F9FA] text-[#1A1A2E] flex flex-col">
      {/* Notification Toast */}
      <NotificationToast
        notification={notification}
        onDismiss={() => setNotification(null)}
      />

      {/* Header */}
      <header className="bg-white border-b border-[#DEE2E6] py-3 px-6 sticky top-0 z-[5000] shadow-[0_2px_8px_rgba(0,0,0,0.06)]">
        <div className="max-w-[1600px] mx-auto flex items-center gap-4">
          <img src="/emblem-india.png" alt="National Emblem" className="h-12 w-auto object-contain" />
          <img src="/azadi-logo.png" alt="Azadi Ka Amrit Mahotsav" className="h-16 w-auto object-contain hidden sm:block" />
          <div className="border-l border-[#DEE2E6] pl-4 ml-1">
            <h1 className="text-xl font-bold tracking-wide text-[#1A237E]">KERALA FLOOD RESCUE PORTAL</h1>
            <div className="text-[10px] text-[#5A6070] tracking-[0.2em] mt-0.5">ESC ADMIN DASHBOARD &nbsp;•&nbsp; Government of Kerala &nbsp;•&nbsp; കേരള സർക്കാർ</div>
          </div>
          <div className="ml-auto flex items-center gap-6">
            <img src="/ksdma-logo.png" alt="KSDMA" className="h-32 w-auto object-contain hidden md:block" />
            <div className="text-right hidden sm:block">
              <div className="text-xs font-mono text-[#1A237E] font-bold">{clock.toLocaleTimeString()}</div>
              <div className="text-[9px] text-[#8C919A]">{clock.toLocaleDateString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })}</div>
            </div>
            <a href="/sos" className="text-[10px] text-[#D32F2F] hover:text-[#B71C1C] uppercase tracking-widest transition-colors font-bold border border-[#D32F2F]/30 px-3 py-1.5 rounded-lg hover:border-[#D32F2F]">
              🆘 SOS Page
            </a>
            <div className={`text-[10px] uppercase font-bold tracking-widest flex items-center gap-2 ${online ? "text-[#006241]" : "text-[#D32F2F]"}`}>
              <span className={`w-2 h-2 rounded-full ${online ? "bg-[#006241] animate-pulse" : "bg-[#D32F2F]"}`}></span>
              {online ? "BACKEND LIVE" : "DISCONNECTED"}
            </div>
          </div>
        </div>
      </header>

      <main className="p-6 max-w-[1600px] mx-auto flex-1">
        <div className="grid grid-cols-1 md:grid-cols-4 gap-4 mb-6">
          <StatCard label="Active Incidents" value={incidents.filter(i=>i.status!=="Resolved").length} borderColorCls="border-[#D32F2F]" textCls="text-[#D32F2F]" />
          <StatCard label="Fleet Deployment" value={`${rescueUnits.filter(u=>u.status==='Deployed').length}/${rescueUnits.length}`} sub="Units active in field" borderColorCls="border-[#E65100]" textCls="text-[#E65100]" />
          <StatCard label="Victims Managed" value={victims.length} sub="Evacuated / Placed" borderColorCls="border-[#1A237E]" textCls="text-[#1A237E]" />
          <StatCard label="Available Beds" value={resources.reduce((s, r)=>s+r.cap_avail, 0)} sub="All resources" borderColorCls="border-[#006241]" textCls="text-[#006241]" />
        </div>

        <div className="flex flex-wrap gap-2 mb-6 bg-white p-2 rounded-xl border border-[#DEE2E6] shadow-sm">
          {TABS.map(t => (
            <button key={t.id} onClick={() => setTab(t.id)} className={`px-5 py-2.5 rounded-lg text-xs font-bold tracking-widest uppercase transition-all duration-300 ${tab === t.id ? 'bg-[#1A237E] text-white shadow-lg' : 'text-[#5A6070] hover:bg-[#F0F2F5] hover:text-[#1A237E]'}`}>
              {t.label}
            </button>
          ))}
        </div>

        {tab === "map" && (
          <div className="gov-card p-6">
            <h2 className="text-sm font-bold text-[#5A6070] tracking-widest uppercase mb-4 border-b border-[#DEE2E6] pb-2">Live Incident Map</h2>
            <LeafletMap incidents={incidents} resources={resources} rescueUnits={rescueUnits} />
          </div>
        )}

        {tab === "fleet" && (
          <div className="gov-card p-6">
            <h2 className="text-sm font-bold text-[#5A6070] tracking-widest uppercase mb-4 border-b border-[#DEE2E6] pb-2">Live Rescue Fleet Status</h2>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {["Fire_Rescue", "Fishermen", "NDRF", "IAF_Navy", "Army"].map(type => (
                <div key={type} className="bg-[#FAFBFC] border border-[#DEE2E6] rounded-xl p-4">
                  <h3 className="text-[#1A237E] font-bold uppercase tracking-widest text-xs mb-3 border-b border-[#DEE2E6] pb-2">{type.replace('_',' ')}</h3>
                  <div className="space-y-2">
                    {rescueUnits.filter(u=>u.unit_type===type).map(u => (
                      <div key={u.id} className="flex items-center justify-between p-2 rounded bg-white border border-transparent hover:border-[#DEE2E6] transition-colors shadow-sm">
                        <div>
                          <div className="text-sm text-[#1A1A2E] font-semibold">{u.name} <span className="text-[10px] text-[#8C919A] font-mono font-normal ml-2">({u.boat_type})</span></div>
                          <div className="text-[10px] text-[#5A6070] font-mono mt-0.5">Sorties: {u.sorties_completed} | Cap: {u.victim_capacity} victims</div>
                        </div>
                        <div className="text-right">
                          <div className={`text-[10px] uppercase font-bold tracking-widest ${u.status==='Available'?'text-[#006241]':u.status==='Deployed'?'text-[#E65100]':'text-[#F57F17]'}`}>
                            {u.status}
                          </div>
                          {u.current_incident_id && <div className="text-[10px] text-[#8C919A] font-mono mt-0.5">INC #{u.current_incident_id}</div>}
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
            <h2 className="text-sm font-bold text-[#5A6070] tracking-widest uppercase mb-4 border-b border-[#DEE2E6] pb-2">Victim Manifest — Individual Tracking</h2>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs font-sans">
                <thead className="text-[#8C919A] border-b border-[#DEE2E6] font-mono uppercase tracking-wider text-[10px]">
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
                      <td className="p-3 text-[#1A237E] font-mono font-bold">#{v.incident_id}</td>
                      <td className="p-3 text-[#1A1A2E] font-medium">{v.name}</td>
                      <td className="p-3 text-[#5A6070] font-mono text-[10px]">{v.aadhar_id_masked || maskAadhaar(v.aadhar_id)}</td>
                      <td className="p-3 text-[#5A6070]">{v.gender}</td>
                      <td className="p-3"><span className={`px-2 py-0.5 rounded text-[9px] uppercase tracking-wider border ${SEVERITY_COLOR[v.severity]}`}>{v.severity}</span></td>
                      <td className="p-3 text-[#5A6070] text-[10px]">
                        {v.needs_medical ? <span className="mr-2 border border-[#D32F2F] text-[#D32F2F] px-1 rounded">Medical</span> : ''}
                        {v.is_lgbtq ? <span className="mr-2 border border-[#7B1FA2] text-[#7B1FA2] px-1 rounded">LGBTQ+</span> : ''}
                        {v.is_disability ? <span className="border border-[#F57F17] text-[#F57F17] px-1 rounded">Disability</span> : ''}
                      </td>
                      <td className="p-3">
                        <span className={`font-bold text-[10px] uppercase ${
                          v.status==='Reported' ? 'text-[#D32F2F]' :
                          v.status==='In_Transit' ? 'text-[#F57F17] animate-pulse' :
                          v.status==='Evacuated' ? 'text-[#E65100]' :
                          v.status==='Deferred' ? 'text-[#D32F2F] animate-pulse' :
                          'text-[#006241]'
                        }`}>{v.status === 'Deferred' ? '⏸ DEFERRED' : v.status}</span>
                      </td>
                      <td className="p-3 text-[#006241] font-mono">
                        {v.placed_at_name ? <>{v.placed_at_type==='Hospital'?'🏥':'⛺'} {v.placed_at_name}</> : <span className="text-[#CED4DA]">—</span>}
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
            <h2 className="text-sm font-bold text-[#5A6070] tracking-widest uppercase mb-4 border-b border-[#DEE2E6] pb-2">AI Transparency Ledger</h2>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs font-sans">
                <thead className="text-[#8C919A] border-b border-[#DEE2E6] font-mono uppercase tracking-wider text-[10px]">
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
                    <>
                      <tr key={log.id} className="hover:bg-[#F8F9FA] transition duration-150">
                        <td className="p-3 font-mono text-[#1A237E] font-bold cursor-pointer hover:underline" onClick={() => {setStreamId(log.incident_id); setTab("trace");}}>#{log.incident_id}</td>
                        <td className="p-3 text-[#5A6070] font-mono text-[10px]">{maskAadhaar(log.aadhar_id)}</td>
                        <td className="p-3 font-semibold text-[#1A1A2E]">{log.agent}</td>
                        <td className="p-3"><span className={`px-2 py-1 rounded text-[10px] font-bold border ${DECISION_COLOR[log.decision]}`}>{log.decision}</span></td>
                        <td className="p-3 text-[#5A6070] max-w-sm leading-relaxed">{log.reasoning?.slice(0, 120)}{log.reasoning?.length > 120 ? '...' : ''}</td>
                        <td className="p-3 text-[#8C919A] hidden md:table-cell text-[10px] italic">📜 {log.citation || "—"}</td>
                        <td className="p-3 text-[#E65100] hidden lg:table-cell text-[10px] font-mono">{log.fleet_check || "—"}</td>
                        <td className="p-3">
                          <button
                            onClick={() => toggleAuditExpand(log.id)}
                            className="text-[10px] text-[#1A237E] hover:text-white hover:bg-[#1A237E] border border-[#1A237E]/30 px-2 py-1 rounded transition-colors"
                          >
                            {expandedAudit.has(log.id) ? "▼ Hide" : "▶ Show"}
                          </button>
                        </td>
                      </tr>
                      {expandedAudit.has(log.id) && (
                        <tr key={`${log.id}-detail`}>
                          <td colSpan={8} className="p-4 bg-[#F8F9FA] border-l-3 border-[#1A237E]">
                            <div className="space-y-2 text-xs">
                              <div className="text-[10px] text-[#1A237E] uppercase tracking-widest font-bold mb-2">
                                🧠 Model Reasoning & Consensus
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
                                <div className="mt-2 text-[#8C919A] italic">
                                  📜 Legal: {log.citation}
                                </div>
                              )}
                            </div>
                          </td>
                        </tr>
                      )}
                    </>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {tab === "trace" && (
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 h-[600px]">
            <div className="lg:col-span-3 gov-card p-6 flex flex-col h-full">
              <div className="flex items-center justify-between mb-4 border-b border-[#DEE2E6] pb-2">
                <h2 className="text-sm font-bold text-[#5A6070] tracking-widest uppercase">Agent Thought Stream & System Timeline</h2>
                <div className="flex items-center gap-4">
                  <span className="text-xs text-[#8C919A] font-mono">INCIDENT ID:</span>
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
            <h2 className="text-sm font-bold text-[#5A6070] tracking-widest uppercase mb-4 border-b border-[#DEE2E6] pb-2">Resource Capacity Network</h2>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
              {resources.map(r => (
                <div key={r.id} className="bg-white border border-[#DEE2E6] rounded-xl p-4 shadow-sm hover:shadow-md hover:border-[#1A237E]/30 transition-all">
                  <div className="flex justify-between items-start mb-2">
                    <div>
                      <div className="font-semibold text-xs text-[#1A1A2E]">{r.name}</div>
                      <div className="text-[10px] text-[#8C919A] font-mono mt-1">{r.type} {r.type==='Shelter' ? `[${r.shelter_type}]` : ''}</div>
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
