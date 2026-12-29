// Staff page: callbacks, appointments, knowledge gaps and transcripts.

const $ = (id) => document.getElementById(id);
const KEY = "staff-token";
const KINDS = { emergency: "Təcili", request: "Zəng istəyi", technical: "Texniki" };

const storage = {
  get: () => { try { return sessionStorage.getItem(KEY); } catch { return null; } },
  set: (value) => { try { sessionStorage.setItem(KEY, value); } catch { /* the token stays in memory */ } },
  clear: () => { try { sessionStorage.removeItem(KEY); } catch { /* nothing stored */ } },
};
let token = storage.get();

const when = (iso) =>
  new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Baku", day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit",
  }).format(new Date(iso)).replaceAll("/", ".").replace(",", "");

async function call(path, method = "GET") {
  const response = await fetch(`/api/staff${path}`, { method, headers: { Authorization: `Bearer ${token}` } });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw Object.assign(new Error(body.detail ?? `HTTP ${response.status}`), { status: response.status });
  }
  return response.status === 204 ? null : response.json();
}

function button(label, action) {
  const element = document.createElement("button");
  element.type = "button";
  element.textContent = label;
  element.addEventListener("click", async () => {
    element.disabled = true;
    try { await action(); } catch (error) { alert(error.message); } finally { element.disabled = false; }
  });
  return element;
}

function table(target, headers, rows, empty) {
  if (!rows.length) {
    const note = document.createElement("p");
    note.className = "empty";
    note.textContent = empty;
    $(target).replaceChildren(note);
    return;
  }
  const element = document.createElement("table");
  const head = element.createTHead().insertRow();
  headers.forEach((h) => { const th = document.createElement("th"); th.scope = "col"; th.textContent = h; head.append(th); });
  const body = element.createTBody();
  for (const { cells, className = "" } of rows) {
    const line = body.insertRow();
    line.className = className;
    cells.forEach((c) => line.insertCell().append(c ?? "–"));
  }
  $(target).replaceChildren(element);
}

async function showTranscript(id) {
  const messages = await call(`/conversations/${id}`);
  $("transcript-log").replaceChildren(
    ...messages.map((m) => Object.assign(document.createElement("li"), { className: m.role, textContent: m.content })),
  );
  $("transcript").showModal();
}

async function load() {
  const data = await call("/overview");
  const open = data.handoffs.filter((h) => h.status === "open").length;
  $("handoff-count").textContent = open ? `(${open} açıq)` : "";
  table("handoffs", ["Növ", "Səbəb", "Ad", "Telefon", "Vaxt", ""], data.handoffs.map((h) => ({
    className: h.status === "done" ? "done" : h.kind === "emergency" ? "urgent" : "",
    cells: [KINDS[h.kind], h.reason, h.patient_name, h.phone, when(h.created_at),
      h.status === "open" ? button("Həll olundu", async () => { await call(`/handoffs/${h.id}/resolve`, "POST"); await load(); }) : "Bağlanıb"],
  })), "Açıq müraciət yoxdur.");
  table("appointments", ["Vaxt", "Pasiyent", "Telefon", "Xidmət", "Həkim", "Kod", ""], data.appointments.map((a) => ({
    className: a.status === "cancelled" ? "done" : "",
    cells: [when(a.starts_at), a.patient_name, a.phone, a.service, a.doctor, a.code,
      a.status === "booked"
        ? button("Ləğv et", async () => {
            if (confirm(`${a.patient_name}, ${when(a.starts_at)}: qəbul ləğv edilsin?`)) {
              await call(`/appointments/${a.code}/cancel`, "POST");
              await load();
            }
          })
        : "Ləğv edilib"],
  })), "Qəbul yoxdur.");
  table("unanswered", ["Sual", "Vaxt"], data.unanswered.map((u) => ({ cells: [u.question, when(u.created_at)] })),
    "Cavabsız sual yoxdur.");
  table("conversations", ["Başlayıb", "Kanal", "İlk mesaj", "Mesaj sayı", ""], data.conversations.map((c) => ({
    cells: [when(c.started_at), c.channel === "voice" ? "Səs" : "Yazı", c.first_message, String(c.message_count),
      button("Oxu", () => showTranscript(c.id))],
  })), "Hələ danışıq yoxdur.");
}

async function enter() {
  try {
    await load();
    storage.set(token);
    $("login").hidden = true;
    $("board").hidden = $("refresh").hidden = false;
  } catch (error) {
    storage.clear();
    $("login-error").textContent = error.status === 401 ? "Açar düzgün deyil." : `Daxil olmaq alınmadı: ${error.message}`;
  }
}

$("login").addEventListener("submit", (event) => { event.preventDefault(); token = $("token").value; enter(); });
$("refresh").addEventListener("click", () => load().catch((error) => alert(error.message)));
if (token) enter();
