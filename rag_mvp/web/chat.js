"use strict";

const profile = document.querySelector("#profile");
const requestExample = document.querySelector("#request-example");
const form = document.querySelector("#chat-form");
const input = document.querySelector("#message");
const send = document.querySelector("#send");
const messages = document.querySelector("#messages");
const welcome = document.querySelector("#welcome");
const welcomeTitle = document.querySelector("#welcome-title");
const welcomeText = document.querySelector("#welcome-text");
const examples = document.querySelector("#examples");
const snapshotDate = new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "medium", timeStyle: "short", timeZone: "Europe/Moscow",
});
const reset = document.querySelector("#reset-dialog");
const feedback = document.querySelector("#feedback");
let userId = null;

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Запрос не выполнен.");
  return payload;
}

function setProfile(value) {
  userId = value;
  profile.value = value || "";
  requestExample.hidden = value !== "U-A";
  reset.disabled = input.disabled = send.disabled = !value;
  input.value = "";
  input.placeholder = value ? "Например, можно ли запустить мою заявку?" : "Выберите демо-профиль";
  messages.replaceChildren();
  messages.hidden = true;
  welcome.hidden = false;
  welcomeTitle.textContent = value ? "С чего начнём?" : "Начните с выбора профиля";
  welcomeText.textContent = value
    ? "Выберите быстрый сценарий или задайте свой вопрос."
    : "Демо-профиль определяет, какие заявки и квоты видны в чате.";
  feedback.textContent = "";
}

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function addMessage(author, text) {
  const block = document.createElement("article");
  block.className = author === "Вы" ? "user" : "assistant";
  block.append(element("h2", author));
  if (text) block.append(element("p", text));
  welcome.hidden = true;
  messages.hidden = false;
  messages.append(block);
  messages.scrollTop = messages.scrollHeight;
  return block;
}

function render(result) {
  const block = addMessage("GPU-ассистент", result.answer);
  for (const card of result.cards) {
    const section = document.createElement("section");
    section.className = "card";
    section.append(element("h3", card.title));
    const fields = document.createElement("dl");
    for (const [name, value] of Object.entries(card.fields)) {
      fields.append(element("dt", name), element("dd", value));
    }
    section.append(fields);
    if (card.as_of) {
      const date = new Date(card.as_of);
      const stamp = element("time", Number.isNaN(date.getTime()) ? card.as_of : snapshotDate.format(date) + " МСК");
      stamp.dateTime = card.as_of;
      section.append(stamp);
    }
    block.append(section);
  }
  if (result.sources.length) {
    const sources = document.createElement("details");
    sources.className = "sources";
    sources.append(element("summary", `Источники · ${result.sources.length}`));
    const list = document.createElement("ul");
    for (const source of result.sources) {
      list.append(element("li", [source.title, source.path, source.locator].join(" · ")));
    }
    sources.append(list);
    block.append(sources);
  }
  if (Array.isArray(result.suggestions) && result.suggestions.length) {
    const suggestions = document.createElement("div");
    suggestions.className = "suggestions";
    suggestions.setAttribute("aria-label", "Варианты ответа");
    for (const message of result.suggestions) {
      const button = element("button", message);
      button.type = "button";
      button.addEventListener("click", () => submitMessage(message));
      suggestions.append(button);
    }
    block.append(suggestions);
  }
  messages.scrollTop = messages.scrollHeight;
}

profile.addEventListener("change", async () => {
  const selection = profile.value;
  profile.disabled = reset.disabled = send.disabled = input.disabled = true;
  try {
    const session = selection ? await api("/api/login", {user_id: selection}) : await api("/api/logout", {});
    setProfile(session.user_id);
  } catch (error) {
    setProfile(userId);
    feedback.textContent = error.message;
  } finally {
    profile.disabled = false;
  }
});

examples.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (!userId) {
    profile.focus();
    return;
  }
  if (input.disabled) return;
  input.value = button.dataset.prompt || button.textContent;
  input.focus();
});

async function submitMessage(message) {
  if (!message || !userId || send.disabled) return;
  profile.disabled = reset.disabled = send.disabled = input.disabled = true;
  const previousSuggestions = messages.querySelectorAll(".suggestions button:not(:disabled)");
  for (const button of previousSuggestions) button.disabled = true;
  feedback.textContent = "Ищу ответ…";
  const sent = addMessage("Вы", message);
  input.value = "";
  try {
    render(await api("/api/chat", {message}));
    feedback.textContent = "";
  } catch (error) {
    sent.remove();
    if (!messages.children.length) {
      messages.hidden = true;
      welcome.hidden = false;
    }
    input.value = message;
    feedback.textContent = error.message + " Повторите отправку.";
    for (const button of previousSuggestions) button.disabled = false;
  } finally {
    profile.disabled = reset.disabled = send.disabled = input.disabled = false;
    input.focus();
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  submitMessage(input.value.trim());
});
reset.addEventListener("click", () => submitMessage("Сбросить диалог"));

profile.disabled = true;
api("/api/session").then((session) => setProfile(session.user_id))
  .catch(() => setProfile(null)).finally(() => { profile.disabled = false; });
