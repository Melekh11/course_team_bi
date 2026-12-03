"use strict";

const profile = document.querySelector("#profile");
const requestExample = document.querySelector("#request-example");
const form = document.querySelector("#chat-form");
const input = document.querySelector("#message");
const send = document.querySelector("#send");
const messages = document.querySelector("#messages");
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
  messages.replaceChildren();
  feedback.textContent = value ? "" : "Выберите демо-профиль, чтобы открыть чат.";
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
  messages.append(block);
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
    if (card.as_of) section.append(element("small", card.as_of));
    block.append(section);
  }
  if (result.sources.length) {
    const list = document.createElement("ul");
    for (const source of result.sources) {
      list.append(element("li", [source.title, source.path, source.locator].join(" · ")));
    }
    block.append(element("h3", "Источники"), list);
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
  block.scrollIntoView({block: "nearest"});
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

document.querySelector("#examples").addEventListener("click", (event) => {
  if (event.target.tagName !== "BUTTON" || input.disabled) return;
  input.value = event.target.textContent;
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
