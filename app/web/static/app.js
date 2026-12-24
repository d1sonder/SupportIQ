const one = (selector, root = document) => root.querySelector(selector);
const activeSection = one(".kb-list [aria-current=page]");
if (activeSection) {
  const list = activeSection.parentElement;
  const offset =
    activeSection.getBoundingClientRect().top -
    list.getBoundingClientRect().top;
  if (offset + activeSection.offsetHeight > list.clientHeight) {
    list.scrollTop += offset - list.clientHeight / 2;
  }
}
// Смена аккаунта в другой вкладке должна закрыть старую карточку и её черновик.
const sessionChanges = window.BroadcastChannel
  ? new BroadcastChannel("supportiq-session")
  : null;
if (one("#auth")) sessionStorage.clear();
function changeSession(path, notify = true) {
  sessionStorage.clear();
  if (notify) sessionChanges?.postMessage("changed");
  location.replace(path);
}
sessionChanges?.addEventListener("message", () => changeSession("/", false));
window.addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});
one("#show-password")?.addEventListener("click", (event) => {
  const field = one("#password");
  const show = field.type === "password";
  field.type = show ? "text" : "password";
  event.currentTarget.setAttribute(
    "aria-label",
    show ? "Скрыть пароль" : "Показать пароль",
  );
});
function countMessage() {
  const message = one("#description");
  one("#length").textContent = message.value.length + " / " + message.maxLength;
}
if (one("#contact")) {
  countMessage();
  one("#description").addEventListener("input", countMessage);
  one("#compose-again").addEventListener("click", () => {
    one("#receipt").hidden = true;
    one("#compose").hidden = false;
    one("#subject").focus();
  });
}
function showReceipt(id) {
  one("#contact").reset();
  countMessage();
  one("#compose").hidden = true;
  one("#ticket-id").textContent = id;
  one("#receipt").hidden = false;
  one("#receipt h1").focus();
}
for (const el of document.querySelectorAll("time[datetime]")) {
  el.textContent = new Date(el.dateTime).toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}
const notice = one("#notice");
const flash = sessionStorage.getItem("notice");
if (flash && notice) {
  notice.hidden = false;
  notice.textContent = flash;
  sessionStorage.removeItem("notice");
}
one("#filters")?.addEventListener("submit", (e) => {
  for (const input of e.target.elements)
    if (!input.value) input.disabled = true;
});
let sending = false;
document.addEventListener("submit", async (event) => {
  const form = event.target;
  const path = form.dataset.api;
  if (!path) return;
  event.preventDefault();
  // Пока Qwen отвечает, оператор всё ещё может выйти из учётной записи.
  if (sending && path !== "/auth/logout") return;
  if (form.getAttribute("aria-busy") === "true") return;
  const button = event.submitter || one("button:not([type=button])", form);
  const body = Object.fromEntries(new FormData(form, button));
  if (path.startsWith("/tickets/"))
    body.version = Number(one("[data-version]").dataset.version);
  for (const key of ["category", "priority", "assignee"])
    if (body[key] === "") body[key] = null;
  let error = one("[role=alert]", form);
  if (!error) {
    error = document.createElement("div");
    error.setAttribute("role", "alert");
    form.append(error);
  }
  error.textContent = "";
  if (path !== "/auth/logout") sending = true;
  form.setAttribute("aria-busy", "true");
  button.disabled = true;
  button.classList.add("loading");
  try {
    const response = await fetch("/api/v1" + path, {
      method: form.dataset.method || "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (
      response.status === 401 &&
      path !== "/auth/login" &&
      path !== "/auth/register"
    ) {
      changeSession("/login");
      return;
    }
    const data = await response.json();
    if (!response.ok) {
      if (path.endsWith("/analyses") && [502, 504].includes(response.status)) {
        location.reload();
        return;
      }
      error.textContent = data.message || "Не удалось выполнить запрос.";
      if (
        path.startsWith("/tickets/") &&
        (response.status >= 502 || response.status === 409)
      ) {
        if (data.request_id)
          error.textContent += " · " + data.request_id.slice(0, 8);
        const refresh = document.createElement("a");
        refresh.href = location.href;
        refresh.textContent = " Обновить карточку";
        error.append(refresh);
      }
      return;
    }
    if (path.startsWith("/auth/")) {
      changeSession(data.redirect);
      return;
    }
    if (path === "/support") {
      showReceipt(data.id);
      return;
    }
    sessionStorage.removeItem("edit:" + path);
    if (path === "/tickets") location.assign("/tickets/" + data.id);
    else {
      if (!path.endsWith("/analyses")) {
        sessionStorage.setItem(
          "notice",
          body.reply && body.action !== "reject"
            ? "Ответ сохранён. Клиенту ничего не отправлено"
            : "Изменения сохранены",
        );
      }
      history.replaceState(null, "", location.pathname + location.search);
      location.reload();
    }
  } catch {
    error.textContent =
      "Не удалось получить ответ. Проверьте подключение и повторите.";
  } finally {
    button.disabled = false;
    button.classList.remove("loading");
    form.removeAttribute("aria-busy");
    if (path !== "/auth/logout") sending = false;
  }
});
for (const link of document.querySelectorAll('a[href^="#src-"]')) {
  link.addEventListener("click", () => {
    one(link.hash).open = true;
  });
}
for (const form of document.querySelectorAll(".review")) {
  const box = one("textarea", form);
  const update = () => {
    const edited = box.value.trim() !== box.defaultValue.trim();
    const button = one("button", form);
    button.value = edited ? "edit" : "accept";
    button.textContent = edited ? "Подтвердить с правкой" : "Подтвердить ответ";
  };
  box.addEventListener("input", update);
}
for (const box of document.querySelectorAll(
  "form[data-api] textarea[name=reply]",
)) {
  const key = "edit:" + box.form.dataset.api;
  if (sessionStorage.getItem(key)) {
    box.value = sessionStorage.getItem(key);
    box.dispatchEvent(new Event("input"));
  }
  box.addEventListener("input", () => sessionStorage.setItem(key, box.value));
}
