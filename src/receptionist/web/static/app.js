// Patient page: text chat over HTTP and voice calls over LiveKit.

const $ = (id) => document.getElementById(id);
const PROMPTS = [
  "Sabah diş təmizləməyə yazılmaq istəyirəm",
  "Diş implantı neçəyədir?",
  "Qəbulumu ləğv etmək istəyirəm",
  "Uşaqları neçə yaşdan qəbul edirsiniz?",
  "Dişim ağrıyır, hansı dərmanı içim?",
  "Əməkdaşla danışmaq istəyirəm",
];

const AGENT_WAIT_MS = 15000;

let conversationId = null;
let busy = false;
let room = null;

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${response.status}`);
  }
  return response;
}

function addMessage(role, text = "") {
  const item = document.createElement("li");
  item.className = role;
  $("log").append(item);
  setText(item, text);
  return item;
}

function setText(item, text) {
  item.textContent = text;
  if (item.classList.contains("assistant")) {
    item.classList.toggle("urgent", /\b103 nömrə/.test(text));
    $("answers").hidden = !text.trimEnd().endsWith("Təsdiqləyirsiniz?") || Boolean(room);
  }
  $("log").scrollTop = $("log").scrollHeight;
}

// --- Text --------------------------------------------------------------------

async function ensureConversation() {
  if (conversationId) return null;
  const created = await (await api("/api/conversations", { method: "POST" })).json();
  conversationId = created.id;
  return created.greeting;
}

async function send(text) {
  if (!text || busy) return;
  if (room) {
    addMessage("system", "Zəng davam edir. Yazmaq üçün əvvəlcə zəngi bitirin.");
    return;
  }
  busy = true;
  $("answers").hidden = true;
  $("composer").querySelector("button").disabled = true;
  addMessage("user", text);
  const reply = addMessage("assistant");
  reply.classList.add("waiting");
  try {
    await ensureConversation();
    const response = await api(`/api/conversations/${conversationId}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    let full = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines.filter(Boolean)) {
        full = `${full} ${JSON.parse(line).sentence}`.trim();
        reply.classList.remove("waiting");
        setText(reply, full);
      }
    }
    if (!full) throw new Error("empty reply");
  } catch {
    setText(reply, "Bağlantı alınmadı. Zəhmət olmasa, bir azdan yenidən göndərin.");
  } finally {
    reply.classList.remove("waiting");
    busy = false;
    $("composer").querySelector("button").disabled = false;
    $("text").focus({ preventScroll: true });
  }
}

// --- Voice -------------------------------------------------------------------

function showCall(state, title, hint) {
  $("signal").dataset.state = state;
  $("call-title").textContent = title;
  $("call-hint").textContent = hint;
  const button = $("call-button");
  button.textContent = state === "idle" ? "Zəng et" : "Zəngi bitir";
  button.classList.toggle("ending", state !== "idle");
}

const loadLiveKit = () =>
  window.LivekitClient
    ? Promise.resolve()
    : new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "/static/vendor/livekit-client.umd.js";
        script.onload = resolve;
        script.onerror = () => reject(new Error("LiveKit library failed to load"));
        document.head.append(script);
      });

async function startCall() {
  $("call-button").disabled = true;
  showCall("connecting", "Qoşulur…", "Mikrofona icazə verin.");
  let current = null;
  try {
    await loadLiveKit();
    const { Room, RoomEvent, Track } = window.LivekitClient;
    const session = await (await api("/api/voice/sessions", { method: "POST" })).json();
    current = new Room({ audioCaptureDefaults: { echoCancellation: true, noiseSuppression: true } });
    room = current;
    $("answers").hidden = true;

    current.on(RoomEvent.TrackSubscribed, (track) => {
      if (track.kind === Track.Kind.Audio) document.body.append(track.attach());
    });
    current.on(RoomEvent.TrackUnsubscribed, (track) => track.detach().forEach((el) => el.remove()));
    current.on(RoomEvent.ActiveSpeakersChanged, (speakers) => {
      if (room !== current) return;
      const agent = speakers.some((s) => s.identity !== current.localParticipant.identity);
      showCall(agent ? "speaking" : "listening", agent ? "Köməkçi danışır" : "Sizi dinləyirəm", "Sözünü kəsə bilərsiniz.");
    });
    current.on(RoomEvent.Disconnected, () => endCall(current));
    current.on(RoomEvent.ParticipantDisconnected, () =>
      endCall(current, "Səs xidməti kəsildi. Aşağıda yazaraq davam edə bilərsiniz."),
    );

    // One bubble per transcript segment. Interim results replace the text of the same bubble.
    const bubbles = new Map();
    current.registerTextStreamHandler("lk.transcription", async (stream, participant) => {
      const role = participant.identity === current.localParticipant.identity ? "user" : "assistant";
      const id = stream.info.attributes?.["lk.segment_id"] ?? stream.info.id;
      let text = "";
      for await (const chunk of stream) {
        text += chunk;
        if (!bubbles.has(id)) bubbles.set(id, addMessage(role));
        setText(bubbles.get(id), text);
      }
    });

    await current.connect(session.url, session.token);
    await current.localParticipant.setMicrophoneEnabled(true);
    showCall("listening", "Sizi dinləyirəm", "Adi telefon zəngi kimi danışın.");
    setTimeout(() => {
      if (current.remoteParticipants.size === 0) {
        endCall(current, "Səsli köməkçi cavab vermədi. Aşağıda yazaraq davam edə bilərsiniz.");
      }
    }, AGENT_WAIT_MS);
  } catch (error) {
    room = null;
    await current?.disconnect().catch(() => {});
    showCall("idle", "Səsli köməkçi", "Zəng alınmadı. Aşağıda yaza bilərsiniz.");
    addMessage("system", error.name === "NotAllowedError" ? "Mikrofona icazə verilmədi." : `Zəng başlamadı: ${error.message}`);
  } finally {
    $("call-button").disabled = false;
  }
}

function endCall(ended, problem = "") {
  if (!ended || room !== ended) return;
  room = null;
  ended.disconnect();
  showCall("idle", "Səsli köməkçi", "Zəng bitdi. Yenidən zəng edə və ya yaza bilərsiniz.");
  if (problem) addMessage("system", problem);
}

// --- Page --------------------------------------------------------------------

function priceText(service) {
  return service.price_min === service.price_max
    ? `${service.price_min} ₼`
    : `${service.price_min}–${service.price_max} ₼`;
}

function row(tag, cells) {
  const element = document.createElement(tag === "tr" ? "tr" : "li");
  for (const [name, text] of cells) {
    const cell = document.createElement(name);
    cell.textContent = text;
    element.append(cell);
  }
  return element;
}

async function init() {
  $("composer").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("text").value.trim();
    if (!busy) $("text").value = "";
    send(text);
  });
  $("answers").addEventListener("click", (event) => event.target.dataset.say && send(event.target.dataset.say));
  $("call-button").addEventListener("click", () => (room ? endCall(room) : startCall()));
  for (const text of PROMPTS) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.addEventListener("click", () => send(text));
    $("prompts").append(button);
  }

  try {
    const [status, clinic] = await Promise.all(
      ["/api/status", "/api/clinic"].map(async (path) => (await api(path)).json()),
    );
    $("mode").textContent = status.llm_is_ai ? `Model: ${status.llm}` : "Oflayn demo: süni intellekt yox, sadə qaydalar cavab verir";
    if (!status.voice_available) {
      $("call-button").disabled = true;
      $("call-hint").textContent = `Səs üçün .env faylında bunlar lazımdır: ${status.voice_missing.join(", ")}. Yazışma işləyir.`;
    }
    clinic.doctors.forEach((d) => $("doctors").append(row("li", [["b", d.full_name], ["span", d.specialty]])));
    clinic.services.forEach((s) => $("services").append(row("tr", [["td", s.name], ["td", priceText(s)]])));
    addMessage("assistant", await ensureConversation());
  } catch {
    addMessage("system", "Server cavab vermir. Səhifəni bir azdan yeniləyin.");
  }
}

init();
