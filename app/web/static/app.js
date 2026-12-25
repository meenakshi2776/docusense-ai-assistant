"use strict";
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const csrf = $('meta[name="csrf"]')?.content || "";

let toastTimer;
function toast(text, bad = false) {
  const box = $("#toast");
  box.textContent = text;
  box.classList.toggle("bad", bad);
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, bad ? 7000 : 4000);
}

async function call(method, url, body) {
  const headers = { "X-CSRF-Token": csrf, "X-Requested-With": "docusense" };
  const options = { method, headers, credentials: "same-origin" };
  if (body instanceof FormData) options.body = body;
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; options.body = JSON.stringify(body); }
  let response;
  try { response = await fetch(url, options); } catch { throw new Error("Can't reach the server. Check your connection and try again."); }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && !url.startsWith("/api/auth/")) { location.href = "/login"; throw new Error("Please sign in again."); }
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "That didn't work. Try again.");
  return data;
}

/* Reloading keeps the message by handing it to the next page. */
function finish(then, data, element) {
  const message = data.message || "";
  if (!then || then === "toast") return toast(message || "Done.");
  if (then.startsWith("toast:")) return toast(then.slice(6));
  if (then === "remove") return element.closest("li").remove();
  try { if (message) sessionStorage.setItem("toast", message); } catch { /* storage may be blocked */ }
  if (then === "reload") location.reload(); else location.href = then;
}
try { const kept = sessionStorage.getItem("toast"); if (kept) { sessionStorage.removeItem("toast"); toast(kept); } } catch { /* ignore */ }

function showError(form, text) {
  const box = $(".form-error", form);
  if (box) { box.textContent = text; box.hidden = !text; } else if (text) toast(text, true);
}

function fields(form) {
  const out = {};
  for (const el of form.elements) {
    if (!el.name || el.disabled && el.dataset.list === undefined) continue;
    if (el.dataset.list !== undefined) {
      out[el.name] ||= [];
      if (el.checked) out[el.name].push(el.dataset.list === "number" ? Number(el.value) : el.value);
    } else if (el.type === "checkbox") out[el.name] = el.checked;
    else if (el.type === "number") out[el.name] = Number(el.value);
    else out[el.name] = el.value;
  }
  return out;
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.menu !== undefined) {
    const open = $("#nav").classList.toggle("open");
    button.setAttribute("aria-expanded", open);
  } else if (button.dataset.api) {
    if (button.dataset.confirm && !confirm(button.dataset.confirm)) return;
    const [method, url] = button.dataset.api.split(" ");
    button.disabled = true;
    try { finish(button.dataset.then, await call(method, url, button.dataset.body ? JSON.parse(button.dataset.body) : undefined), button); }
    catch (error) { toast(error.message, true); }
    button.disabled = false;
  } else if (button.dataset.fill) {
    const area = $("textarea", button.form); area.value = button.dataset.fill; area.focus();
  } else if (button.dataset.question) {
    const form = $("form[data-ask]"); form.elements.question.value = button.dataset.question; form.requestSubmit();
  } else if (button.dataset.editTask) openTask(button.dataset.editTask);
  else if (button.dataset.close !== undefined) button.closest("dialog").close();
});

document.addEventListener("submit", async (event) => {
  const form = event.target;
  const kind = ["api", "paste", "ask"].find((k) => form.dataset[k] !== undefined);
  if (!kind) return;
  event.preventDefault();
  showError(form, "");
  const button = $('button[type="submit"]', form);
  button.disabled = true;
  try {
    if (kind === "api") {
      const [method, url] = form.dataset.api.split(" ");
      finish(form.dataset.then, await call(method, url, fields(form)), form);
    } else if (kind === "paste") {
      const data = await call("POST", "/api/import-text", { text: form.elements.text.value, kind: form.dataset.paste });
      const [result] = data.results;
      location.href = `/item/${result.id}`;
    } else await ask(form);
  } catch (error) { showError(form, error.message); }
  button.disabled = false;
});

for (const el of $$("select[data-patch]")) el.addEventListener("change", async () => {
  try { await call("PATCH", el.dataset.patch, { [el.dataset.field]: el.value }); location.reload(); } catch (error) { toast(error.message, true); }
});
for (const el of $$("[data-autosubmit] select")) el.addEventListener("change", () => el.form.requestSubmit());
for (const el of $$("[data-select]")) el.addEventListener("focus", () => el.select());

/* Uploads: one request per file, so a bad file never blocks the others. */
for (const form of $$("form[data-upload]")) {
  const input = $('input[type="file"]', form), list = $(".results", form);
  const send = async (files) => {
    for (const file of files) {
      const line = document.createElement("li");
      line.className = "working"; line.textContent = `Uploading ${file.name}`;
      list.append(line);
      try {
        const body = new FormData(); body.append("files", file);
        const [result] = (await call("POST", `/api/import/${form.dataset.upload}`, body)).results;
        line.className = result.status === "rejected" ? "problem" : "";
        if (result.status === "rejected") line.textContent = result.message;
        else {
          const link = document.createElement("a"); link.href = `/item/${result.id}`; link.textContent = file.name;
          const state = document.createElement("span");
          state.textContent = result.status === "duplicate" ? " was already imported." : " is being read.";
          line.replaceChildren(link, state);
          if (result.status === "queued") { line.dataset.pending = result.id; line.dataset.quietly = ""; watch(); }
        }
      } catch (error) { line.className = "problem"; line.textContent = `${file.name}: ${error.message}`; }
    }
    input.value = "";
  };
  input.addEventListener("change", () => send([...input.files]));
  form.addEventListener("submit", (e) => e.preventDefault());
  for (const name of ["dragover", "dragleave", "drop"]) form.addEventListener(name, (e) => { e.preventDefault(); form.classList.toggle("over", name === "dragover"); });
  form.addEventListener("drop", (e) => send([...e.dataTransfer.files]));
}

/* Poll while something is being processed. */
let watching = false;
async function watch() {
  if (watching) return;
  watching = true;
  while (true) {
    const waiting = $$("[data-pending]");
    if (!waiting.length) break;
    await new Promise((r) => setTimeout(r, 1200));
    let states;
    try { states = await call("GET", `/api/sources/status?ids=${waiting.map((e) => e.dataset.pending).join(",")}`); } catch { continue; }
    let reload = false;
    for (const el of waiting) {
      const state = states[el.dataset.pending];
      if (state !== "ready" && state !== "failed") continue;
      const quietly = el.dataset.quietly !== undefined;
      delete el.dataset.pending;
      if (quietly) $("span", el).textContent = state === "ready" ? " is ready." : " couldn't be read. Open it to see why.";
      else reload = true;
    }
    if (reload) return location.reload();
  }
  watching = false;
}
if ($("[data-pending]")) watch();

async function ask(form) {
  const question = form.elements.question.value.trim();
  const data = await call("POST", "/api/ask", { question, source_id: form.elements.source_id.value || null });
  const box = document.createElement("article");
  box.className = "answer" + (data.found ? "" : " none");
  const add = (tag, name, text, parent = box) => { const el = document.createElement(tag); if (name) el.className = name; el.textContent = text; parent.append(el); return el; };
  add("p", "q", question);
  add("p", "a", data.answer);
  if (data.sources.length) {
    if (!data.found) add("p", "quiet", "The closest passages were:");
    const list = add("ol", "", "");
    for (const s of data.sources) {
      const li = add("li", "", "", list);
      if (s.excerpt && (!data.found || data.mode !== "extractive")) add("blockquote", "", s.excerpt, li);
      const link = add("a", "", s.title + (s.page ? `, page ${s.page}` : ""), li);
      link.href = `/item/${s.source_id}?at=${s.start}#here`;
    }
  }
  form.parentElement.querySelector(".answers").prepend(box);
}

/* Task editor */
const dialog = $("#task-dialog"), taskForm = $("#task-form");
function openTask(id) {
  const task = id === "new" ? { title: "", description: "", due_date: "", due_time: "", priority: "auto", status: "pending", offsets: null } : JSON.parse($(`script[data-task="${id}"]`).textContent);
  taskForm.dataset.id = id;
  $("#task-dialog-title").textContent = id === "new" ? "Add a task" : "Edit task";
  for (const name of ["title", "description", "due_date", "due_time", "priority", "status"]) taskForm.elements[name].value = task[name];
  taskForm.elements.defaults.checked = task.offsets === null;
  for (const box of $$('[name="offset"]', taskForm)) box.checked = (task.offsets || []).includes(Number(box.value));
  $("[data-offsets]").hidden = task.offsets === null;
  $("[data-delete-task]").hidden = id === "new";
  showError(taskForm, "");
  dialog.showModal();
}
taskForm?.elements.defaults.addEventListener("change", (e) => { $("[data-offsets]").hidden = e.target.checked; });
taskForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const e = taskForm.elements, id = taskForm.dataset.id;
  const body = { title: e.title.value, description: e.description.value, due_date: e.due_date.value, due_time: e.due_time.value, priority: e.priority.value, status: e.status.value };
  if (e.due_time.value && !e.due_date.value) return showError(taskForm, "Add a date to go with the time.");
  if (e.defaults.checked) body.use_default_reminders = true;
  else body.reminder_offsets = $$('[name="offset"]:checked', taskForm).map((b) => Number(b.value));
  try { await (id === "new" ? call("POST", "/api/tasks", body) : call("PATCH", `/api/tasks/${id}`, body)); location.reload(); } catch (error) { showError(taskForm, error.message); }
});
$("[data-delete-task]")?.addEventListener("click", async () => {
  if (!confirm("Delete this task and its reminders?")) return;
  try { await call("DELETE", `/api/tasks/${taskForm.dataset.id}`); location.reload(); } catch (error) { showError(taskForm, error.message); }
});

/* Sign-in page */
const authForm = $("[data-auth-form]");
if (authForm) {
  let signup = false;
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  $('[data-auth="guest"]')?.addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { await call("POST", "/api/auth/guest", { timezone }); location.href = "/"; } catch (error) { toast(error.message, true); e.target.disabled = false; }
  });
  $("[data-auth-switch]")?.addEventListener("click", (e) => {
    signup = !signup;
    for (const el of $$("[data-signup]")) el.hidden = !signup;
    const label = signup ? "Create account" : "Sign in";
    $("[data-auth-title]").textContent = label; $("[data-auth-submit]").textContent = label;
    $("[data-forgot]").hidden = signup;
    e.target.textContent = signup ? "I already have an account" : "Create an account";
    authForm.elements.password.autocomplete = signup ? "new-password" : "current-password";
  });
  authForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError(authForm, "");
    const body = { email: authForm.elements.email.value, password: authForm.elements.password.value };
    if (signup) Object.assign(body, { name: authForm.elements.name.value, timezone });
    try { await call("POST", signup ? "/api/auth/signup" : "/api/auth/login", body); location.href = "/"; } catch (error) { showError(authForm, error.message); }
  });
}

/* Password reset */
const forgotForm = $("[data-forgot-form]"), resetForm = $("[data-reset-form]");
forgotForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  showError(forgotForm, "");
  const button = $("button", forgotForm), note = $(".notice", forgotForm);
  button.disabled = true;
  try { const data = await call("POST", "/api/auth/forgot", { email: forgotForm.elements.email.value }); note.textContent = data.message; note.hidden = false; }
  catch (error) { showError(forgotForm, error.message); button.disabled = false; }
});
if (resetForm) {
  const token = location.hash.slice(1);
  history.replaceState(null, "", "/reset"); // keep the token out of history and screenshots
  if (!token) showError(resetForm, "This page needs the link from your email. Open that link again, or ask for a new one.");
  resetForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError(resetForm, "");
    try { await call("POST", "/api/auth/reset", { token, password: resetForm.elements.password.value }); location.href = "/"; } catch (error) { showError(resetForm, error.message); }
  });
}
