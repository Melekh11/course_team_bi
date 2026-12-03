import json
import logging
import re
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .knowledge import Knowledge, ROOT
from .model import Model
from .nlu import IntentModel, configured_model

STATUS = {
    "submitted": ("Подана", "Следите за статусом на портале."),
    "under_review": ("На согласовании", "Дождитесь решения тимлида на портале."),
    "approved": ("Доступ одобрен", "Запросите запуск в корпоративной GPU-среде."),
    "queued": ("В очереди", "Следите за статусом заявки на портале."),
    "running": ("Среда запущена", "Управляйте выделением в корпоративной GPU-среде."),
    "completed": ("Завершена", "Посмотрите итоговый расход на портале."),
    "rejected": ("Отклонена", "Проверьте причину перед подачей новой заявки на портале."),
}
NUMBER = r"-?\d+(?:[.,]\d+)?"
UNITS = r"час(?:а|ов)?\b|минут(?:а|ы)?\b|мин\b|ч\b"
INTERVAL = re.compile(
    rf"({NUMBER})\s*gpu(?!\s*[-‐–]\s*ч)\s*(?:ещ[её]\s+)?(?:на|по|[×x*])?\s*"
    rf"(?:(?:ещ[её]\s+)?(?:на\s+)?({NUMBER})\s*)?({UNITS})", re.I,
)
GPU_COUNT = re.compile(rf"({NUMBER})\s*gpu\b(?!\s*[-‐–]\s*ч)", re.I)
DURATION = re.compile(rf"(?:на\s+)?({NUMBER})\s*({UNITS})", re.I)
CLUSTER = re.compile(r"кластер[а-я]*\s*(?:№\s*)?(\d+)", re.I)
GPU_MODEL = re.compile(r"\b(?:[ahvl]\d{2,4}|rtx\s*\d{4})\b", re.I)
REQUEST_ID = re.compile(r"\breq-\d{1,16}\b", re.I)
QUOTA_ID = re.compile(r"\bq(?:[ab]\d+|public\d+)\b", re.I)
QUOTA_BALANCE = re.compile(r"остат\w*\s+(?:по\s+)?квот|хват[а-я]*\s+(?:ли\s+)?(?:[а-я]+\s+)?квот")
CHECK_LAUNCH = re.compile(
    rf"(?:хват[а-я]*\s+(?:ли\s+)?(?:{NUMBER}\s+)?(?:свободных\s+)?gpu|услови[яй]\s+запуска|"
    r"можно\s+(?:ли\s+)?(?:запуст|выдел)|проверь\s+(?:запуск|условия))"
)
GPU_HOURS = re.compile(rf"({NUMBER})\s*gpu\s*[-‐–]\s*ч(?:ас(?:а|ов)?)?\b", re.I)
FOLLOWUP = re.compile(
    r"статус|когда\s+(?:запуст|старт)|ровно|\bжд[еёу]|мо[яей]\s+заяв|почему\s+(?:отказ|откл)|"
    r"^а\s+хват[а-я]*\s+ли\s+квот",
    re.I,
)
UNAVAILABLE = "Заявка недоступна или не найдена."
DRAFT_FIELDS = (
    ("Цель", "Для какой задачи нужны GPU?"),
    ("Проект", "Как называется проект?"),
    ("Группа кластеров", "Укажите группу кластеров: 1–4 или 5–6."),
    ("Число GPU", "Сколько GPU нужно?"),
    ("Длительность", "На какой срок? Например, «90 минут» или «2 часа»."),
)


def decimal(value):
    return Decimal(str(value).replace(",", "."))


def display(value):
    value = decimal(value)
    with localcontext() as context:
        context.prec = max(context.prec, value.adjusted() + 3)
        rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return format(rounded.normalize(), "f").replace(".", ",")


def balance(quota):
    amounts = [decimal(quota[field]) for field in
               ("limit_gpu_hours", "used_gpu_hours", "active_reserved_gpu_hours")]
    remaining = amounts[0] - sum(amounts[1:])
    return remaining if min(amounts) >= 0 and remaining >= 0 else None


def duration_hours(amount, unit):
    duration = decimal(amount)
    return duration / 60 if unit.lower().startswith("мин") else duration


def valid_count(count):
    return count > 0 and count % 1 == 0


def launch_reply(question):
    remainder = question
    for pattern in (INTERVAL, REQUEST_ID, CLUSTER, GPU_MODEL, QUOTA_ID, GPU_COUNT, DURATION):
        remainder = pattern.sub(" ", remainder)
    return remainder != question and not re.sub(r"\b(?:на|в|и|для|по)\b|[\s,;]+", "", remainder)


def calculation(session, question):
    pending = session.pop("calculation", None)
    followup = pending is not None and (DURATION.fullmatch(question) or GPU_COUNT.fullmatch(question)
                                        or re.fullmatch(NUMBER, question))
    calculating = re.search(r"посчит|рассчита|сколько\s+(?:нужно|спиш)", question)
    intervals = INTERVAL.findall(question)
    actual = bool(re.search(r"спиш|расход|выделили", question))
    if intervals:
        hours = [(decimal(count), duration_hours(duration or 1, unit)) for count, duration, unit in intervals]
    elif followup or calculating:
        pending = pending if followup else {}
        count_match = GPU_COUNT.search(question)
        duration_match = DURATION.search(question)
        count = decimal(count_match[1]) if count_match else pending.get("count")
        duration = duration_hours(*duration_match.groups()) if duration_match else pending.get("duration")
        if followup and count is None and re.fullmatch(NUMBER, question):
            count = decimal(question)
        if count is not None and not valid_count(count):
            session["calculation"] = {"duration": duration, "actual": actual or pending.get("actual")}
            return ["Укажите целое положительное число GPU."], True
        if duration is not None and duration <= 0:
            duration = None
        actual = actual or pending.get("actual")
        if count is None or duration is None:
            session["calculation"] = {"count": count, "duration": duration, "actual": actual}
            prompt = ("Уточните число GPU." if count is None
                      else "Уточните длительность в минутах или часах.")
            return [prompt], True
        hours = [(count, duration)]
    else:
        return [], False
    if any(not valid_count(count) or duration <= 0 for count, duration in hours):
        return ["Укажите целое положительное число GPU и положительную длительность."], True
    total = sum(count * duration for count, duration in hours)
    formula = " + ".join(f"{display(count)} × {display(duration)}" for count, duration in hours)
    title = "Расход по интервалам" if actual else "Запрошено"
    notes = [f"{title}: {formula} = {display(total)} GPU-ч."]
    reserve = re.search(rf"резерв\w*\s+(?:в\s+)?({NUMBER})\s*gpu", question)
    if reserve and decimal(reserve[1]) >= total:
        notes.append(f"Неиспользованный резерв: {display(decimal(reserve[1]) - total)} GPU-ч.")
    return notes, False


def card(title, fields, as_of=None):
    return {"title": title, "fields": fields, "as_of": as_of}


def response(answer="", cards=None, sources=None, clarify=False, suggestions=None):
    result = {"answer": answer, "cards": cards or [], "sources": sources or [],
              "needs_clarification": clarify}
    if suggestions:
        result["suggestions"] = suggestions
    return result


class Chat:
    def __init__(self, data=None, knowledge=None, model=None):
        self.data = data if data is not None else json.loads((ROOT / "demo.json").read_text(encoding="utf-8"))
        self.knowledge = knowledge if knowledge is not None else Knowledge()
        self.model = model if model is not None else Model()
        self.local_nlu = IntentModel()
        self.nlu = configured_model(self.local_nlu)

    def capacity(self, cluster, gpu_model, requested=None):
        snapshot = next((entry for entry in self.data["capacity_snapshots"]
                         if entry["cluster_id"] == cluster and entry["gpu_model"] == gpu_model), None)
        if snapshot is None:
            return card("Доступность GPU", {"Кластер и модель": f"{cluster}, {gpu_model}",
                                            "Данные": "Нет данных о доступности."})
        free = snapshot["free_gpu_count"]
        fields = {"Кластер и модель": f"{cluster}, {gpu_model}", "Свободно GPU": free,
                  "Работоспособных GPU": snapshot["healthy_gpu_count"]}
        if requested is not None:
            fields["Требуется GPU"] = requested
            fields["По снимку"] = "Недостаточно GPU" if free < requested else "Достаточно по числу GPU"
        return card("Доступность GPU по снимку", fields, snapshot["as_of"])

    def quota(self, user, quota_id):
        if quota_id not in user["allowed_quota_ids"]:
            return None
        quota = self.data["quota_snapshots"].get(quota_id)
        if quota and quota["period"] == self.data["period"]:
            return quota
        return None

    def quota_card(self, quota_id, quota):
        if quota is None or balance(quota) is None:
            return card("Месячная квота", {"Квота": quota_id, "Остаток": "Недоступен для выбранного периода."})
        remaining = balance(quota)
        fields = {"Квота": quota_id, "Область": quota["scope"], "Период": quota["period"],
                  "Лимит, GPU-ч": display(quota["limit_gpu_hours"]),
                  "Списано, GPU-ч": display(quota["used_gpu_hours"]),
                  "Активный резерв, GPU-ч": display(quota["active_reserved_gpu_hours"]),
                  "Доступно, GPU-ч": display(remaining)}
        mode = quota["auto_approval_mode"]
        if mode == "fixed":
            fields["Порог автоодобрения, GPU-ч"] = display(quota["auto_approval_value"])
        if mode == "percent_of_remaining":
            fields["Порог автоодобрения, GPU-ч"] = display(remaining * decimal(quota["auto_approval_value"]) / 100)
        if quota["hard_cap_gpu_hours"] is not None:
            fields["Жёсткий предел, GPU-ч"] = display(quota["hard_cap_gpu_hours"])
        return card("Месячная квота", fields, quota["as_of"])

    def launch_check(self, user, cluster, gpu_model, quota_id, requested, duration):
        notes, cards = [], []
        missing = []
        if cluster is None:
            missing.append("кластер")
        if gpu_model is None:
            missing.append("модель GPU")
        if requested is None:
            missing.append("число GPU")
        if duration is None:
            missing.append("длительность")
        if cluster is not None:
            if cluster not in user["allowed_cluster_ids"]:
                return ["Данные по этому кластеру недоступны для выбранного профиля."], [], False
            if gpu_model:
                cards.append(self.capacity(cluster, gpu_model, int(requested) if requested is not None else None))
                notes.append("Снимок свободных GPU не гарантирует запуск.")
            candidates = [entry for entry in user["allowed_quota_ids"]
                          if cluster in self.data["quota_snapshots"].get(entry, {}).get("cluster_ids", [])]
            if quota_id is None and len(candidates) == 1:
                quota_id = candidates[0]
            if quota_id is None and candidates:
                missing.append("квоту (" + ", ".join(candidates) + ")")
            elif quota_id not in candidates:
                notes.append("Квота для выбранного кластера недоступна.")
            else:
                quota = self.quota(user, quota_id)
                quota_card = self.quota_card(quota_id, quota)
                cards.append(quota_card)
                remaining = balance(quota) if quota else None
                if requested is not None and duration is not None and remaining is not None:
                    needed = requested * duration
                    fields = quota_card["fields"]
                    fields["Требуется, GPU-ч"] = display(needed)
                    fields["По остатку"] = "Остатка хватает" if needed <= remaining else "Остатка недостаточно"
                    cap = quota["hard_cap_gpu_hours"]
                    if cap is not None:
                        fields["По жёсткому пределу"] = "Превышен" if needed > decimal(cap) else "Не превышен"
        if missing:
            notes.append("Уточните " + ", ".join(missing) + ".")
        return notes, cards, bool(missing)

    def status_card(self, request_id, item):
        status, action = STATUS[item["status"]]
        fields = {"Заявка": request_id, "Статус": status, "Следующий шаг": action}
        event = next((event for event in self.data["request_events"]
                      if event["request_id"] == request_id and event["event_type"] == item["status"]
                      and event["occurred_at"] == item["status_at"]), None)
        reason = event["reason_text"] if event is not None else item["reason_text"]
        if reason:
            fields["Зафиксированная причина"] = reason
        if item["status"] == "queued":
            estimate = item["wait_estimate"]
            fields["Оценка ожидания"] = (
                f"{estimate['min_minutes']}–{estimate['max_minutes']} мин, снимок {estimate['as_of']}"
                if estimate else "Недостаточно данных для оценки времени запуска."
            )
        return card("Заявка", fields, item["status_at"])

    def finish(self, question, notes, cards, chunks, clarify=False, generation=True):
        chunks = list({chunk["id"]: chunk for chunk in chunks if chunk}.values())[:4]
        sources = []
        if chunks:
            generated = self.model.explain(question, chunks) if generation else None
            if generated:
                explanation, used = generated
                chunks = [chunk for chunk in chunks if chunk["id"] in used]
                notes.append(explanation)
            else:
                notes.append("Выдержки из базы знаний\n\n" + "\n\n".join(chunk["text"] for chunk in chunks))
            sources = [{key: chunk[key] for key in ("title", "path", "locator")} for chunk in chunks]
        if not notes and not cards:
            notes.append("В базе MVP нет подтверждённого правила по этому вопросу.")
        logging.info("chat cards=%s sources=%s clarification=%s", len(cards),
                     [chunk["id"] for chunk in chunks], clarify)
        return response("\n\n".join(notes), cards, sources, clarify)

    def draft(self, session, flow, question, message):
        fields = flow["fields"]
        name, prompt = DRAFT_FIELDS[len(fields)]
        if name == "Группа кластеров":
            group = re.fullmatch(r"(?:кластеры\s+)?(1\s*[-–—]\s*4|5\s*[-–—]\s*6)", question)
            if group is None:
                return response(prompt, clarify=True)
            value = "1–4" if group[1].startswith("1") else "5–6"
        elif name == "Число GPU":
            match = re.fullmatch(rf"({NUMBER})(?:\s*gpu)?", question)
            if match is None or not valid_count(decimal(match[1])):
                return response("Укажите целое положительное число GPU.", clarify=True)
            value = int(decimal(match[1]))
        elif name == "Длительность":
            match = DURATION.fullmatch(question)
            if match is None or decimal(match[1]) <= 0:
                return response("Укажите положительную длительность в минутах или часах.", clarify=True)
            duration = duration_hours(*match.groups())
            value = message.strip()
        else:
            value = message.strip()

        fields[name] = value
        if len(fields) < len(DRAFT_FIELDS):
            return response(DRAFT_FIELDS[len(fields)][1], clarify=True)
        session.pop("flow", None)
        fields["Запрошено, GPU-ч"] = display(fields["Число GPU"] * duration)
        return self.finish("", ["Перенесите черновик в форму заявки на корпоративном портале."],
                           [card("Черновик заявки", fields)], [self.knowledge.select("form")],
                           generation=False)

    def dialogue(self, session, user, question, message, intent):
        flow = session.get("flow", {})
        name = flow.get("intent")
        if intent == "reset":
            for key in ("flow", "launch_check", "calculation", "request_id"):
                session.pop(key, None)
            return response("Диалог сброшен. Можно начать заново, например «Мои заявки» или «Собери черновик заявки».")
        if REQUEST_ID.search(question):
            session.pop("flow", None)
            return None
        if intent:
            for key in ("flow", "launch_check", "calculation"):
                session.pop(key, None)
            if intent == "help":
                return response("Могу собрать черновик заявки, показать ваши заявки и квоты, узнать число "
                                "свободных GPU, рассчитать GPU-часы и объяснить продление. "
                                "Например: «Мои заявки» или «Покажи доступность ускорителей».")
            if intent == "draft":
                session["flow"] = {"intent": "draft", "fields": {}}
                return response(DRAFT_FIELDS[0][1], clarify=True)
            if intent == "requests":
                active = {"submitted", "under_review", "approved", "queued", "running"}
                filters = {"актив": active, "очеред": {"queued"}, "отклон": {"rejected"}}
                selected = next((value for word, value in filters.items() if word in question), set(STATUS))
                cards = [card("Заявка", {"Заявка": key, "Статус": STATUS[item["status"]][0]}, item["status_at"])
                         for key, item in sorted(self.data["requests"].items())
                         if item["owner_id"] == session["user_id"] and item["status"] in selected]
                if not cards:
                    return response("Подходящих заявок у вашего профиля нет.")
                session["flow"] = {"intent": "request_status"}
                options = [entry["fields"]["Заявка"] for entry in cards]
                return response("Укажите ID заявки, чтобы открыть её карточку.", cards,
                                clarify=True, suggestions=options)
            if intent == "request_status":
                session.pop("request_id", None)
                session["flow"] = {"intent": "request_status"}
                return response("Укажите ID вашей заявки в формате REQ-123.", clarify=True,
                                suggestions=["Мои заявки"])
            if intent == "extension":
                session["flow"] = {"intent": intent}
                result = self.finish(message, [], [], [self.knowledge.select("extension")])
                result["answer"] += "\n\nЧтобы сверить статус своей заявки перед продлением, укажите её ID."
                return result
            name = intent
            flow = {"intent": intent}

        if name == "draft":
            return self.draft(session, flow, question, message)
        if name == "request_status" and re.fullmatch(r"(?:req[- ]?)?\d+", question):
            return response("Укажите ID полностью, например в формате REQ-123.", clarify=True)
        if name == "quotas" and (intent or QUOTA_ID.fullmatch(question)):
            quota_id = QUOTA_ID.search(question)
            if quota_id:
                session.pop("flow", None)
                if quota_id[0].upper() not in user["allowed_quota_ids"]:
                    return response("Эта квота недоступна для вашего профиля.")
                return response(cards=[self.quota_card(quota_id[0].upper(), self.quota(user, quota_id[0].upper()))])
            options = user["allowed_quota_ids"]
            if not options:
                return response("Для вашего профиля нет доступных квот.")
            session["flow"] = flow
            return response("Выберите квоту: " + ", ".join(options) + ".",
                            clarify=True, suggestions=options)
        if name == "capacity" and (intent or launch_reply(question) or question.isdecimal()):
            cluster_match = CLUSTER.search(question)
            model_match = GPU_MODEL.search(question)
            cluster = int(cluster_match[1]) if cluster_match else flow.get("cluster")
            if question.isdecimal():
                cluster = int(question)
            gpu_model = model_match[0].upper() if model_match else flow.get("gpu_model")
            if cluster is not None and cluster not in user["allowed_cluster_ids"]:
                session["flow"] = {"intent": name, "gpu_model": gpu_model}
                return response("Данные по этому кластеру недоступны. Укажите доступный кластер.", clarify=True)
            if cluster is None or gpu_model is None:
                session["flow"] = {"intent": name, "cluster": cluster, "gpu_model": gpu_model}
                if cluster is None:
                    options = [f"Кластер {cluster_id}" for cluster_id in user["allowed_cluster_ids"]]
                    if not options:
                        session.pop("flow", None)
                        return response("Для вашего профиля нет доступных кластеров.")
                    return response("Какой кластер проверить?", clarify=True, suggestions=options)
                return response("Какую модель GPU проверить? Например, A100.", clarify=True)
            session.pop("flow", None)
            return response("Доступность на момент снимка.", [self.capacity(cluster, gpu_model)])
        session.pop("flow", None)
        return None

    def answer(self, session, message):
        user_id = session["user_id"]
        user = self.data["users"][user_id]
        question = message.lower().replace("ё", "е").strip().rstrip("?.!")
        has_pending_turn = any(session.get(key) for key in ("flow", "launch_check", "calculation"))
        has_explicit_parameters = any(pattern.search(question) for pattern in
                                     (REQUEST_ID, QUOTA_ID, GPU_COUNT, GPU_HOURS, DURATION, CLUSTER, GPU_MODEL))
        model = self.local_nlu if has_pending_turn or has_explicit_parameters else self.nlu
        intent = model.predict(question)
        if (session.get("flow", {}).get("intent") == "extension"
                and REQUEST_ID.fullmatch(question)):
            question = f"как продлить заявку {question}"
        if intent == "launch":
            question = f"проверь условия запуска {question}"
        result = self.dialogue(session, user, question, message, intent)
        if result is not None:
            return result
        pending_check = session.pop("launch_check", None)
        if pending_check and launch_reply(question):
            question = f"{pending_check} {question}"
        request_ids = list(dict.fromkeys(REQUEST_ID.findall(question.upper())))
        if len(request_ids) > 1:
            session.pop("request_id", None)
            return response("Уточните один идентификатор заявки.", clarify=True)

        explicit_id = request_ids[0] if request_ids else None
        if explicit_id:
            session.pop("request_id", None)
            session.pop("calculation", None)
        request_id = explicit_id or (session.get("request_id") if FOLLOWUP.search(question) else None)
        item = self.data["requests"].get(request_id)
        if request_id and (item is None or item["owner_id"] != user_id):
            session.pop("request_id", None)
            general = re.search(r"\bи\s+как\s+(.+)", question)
            chunks = self.knowledge.search(general.group(1)) if general else []
            return self.finish("", [UNAVAILABLE], [], chunks, generation=False)

        if item:
            session["request_id"] = request_id
        if re.search(r"\b(?:пересмотри|одобри|измени|согласуй|подай|отмени|запусти)\b", question):
            return response("Выполните действие в корпоративном портале. Для пересмотра квоты "
                            "подготовьте обоснование потребности, для работы с заявкой откройте её карточку.")

        cluster_match = CLUSTER.search(question)
        model_match = GPU_MODEL.search(question)
        quota_match = QUOTA_ID.search(question)
        cluster = int(cluster_match[1]) if cluster_match else (item["cluster_id"] if item else None)
        gpu_model = model_match[0].upper() if model_match else (item["gpu_model"] if item else None)
        quota_id = quota_match[0].upper() if quota_match else None
        if quota_id is None and item and cluster == item["cluster_id"]:
            quota_id = item["quota_id"]
        asks_capacity = re.search(r"свобод|наличие|доступн\w*\s+gpu|есть ли\s+gpu", question)
        quota_question = bool(quota_match or QUOTA_BALANCE.search(question))
        joint = bool(CHECK_LAUNCH.search(question) or (quota_question and asks_capacity)
                     or (item and (quota_question or asks_capacity)))
        notes, cards, chunks = [], [], []
        clarify = False

        if item:
            cards.append(self.status_card(request_id, item))
            if not joint and item["status"] == "queued" and cluster in user["allowed_cluster_ids"] and gpu_model:
                cards.append(self.capacity(cluster, gpu_model, item["gpu_count"]))
                notes.append("Снимок свободных GPU не гарантирует запуск.")
            if item["reason_code"] in {"HARD_CAP_EXCEEDED", "AUTO_THRESHOLD_REACHED"}:
                chunks.append(self.knowledge.select("approval"))

        if joint:
            session.pop("calculation", None)
            count_match = GPU_COUNT.search(question)
            duration_match = DURATION.search(question)
            requested = decimal(count_match[1]) if count_match else (item["gpu_count"] if item else None)
            minutes = item["duration_minutes"] if item else None
            duration = (duration_hours(*duration_match.groups()) if duration_match
                        else duration_hours(minutes, "мин") if minutes is not None else None)
            if requested is not None and not valid_count(requested):
                return response("Укажите целое положительное число GPU.", clarify=True)
            if duration is not None and duration <= 0:
                return response("Укажите положительную длительность.", clarify=True)
            check_notes, check_cards, clarify = self.launch_check(
                user, cluster, gpu_model, quota_id, requested, duration
            )
            if clarify and len(question) <= 2000:
                session["launch_check"] = question
            if re.search(r"продл|вытесн|правил|автоодобр|приоритет|простои|простое", question):
                chunks.extend(self.knowledge.search(question))
            return self.finish(message, notes + check_notes, cards + check_cards, chunks, clarify, generation=False)

        if asks_capacity or (model_match and re.search(r"сколько|имеется|есть ли", question)):
            if cluster is None or gpu_model is None:
                notes.append("Уточните кластер и модель GPU.")
                clarify = True
            elif cluster not in user["allowed_cluster_ids"]:
                notes.append("Данные по этому кластеру недоступны для выбранного профиля.")
            elif not any(entry["title"] == "Доступность GPU по снимку" for entry in cards):
                cards.append(self.capacity(cluster, gpu_model))
                notes.append("Снимок свободных GPU не гарантирует запуск.")

        if quota_question and quota_id is None:
            candidates = [entry for entry in user["allowed_quota_ids"] if cluster is None
                          or cluster in self.data["quota_snapshots"].get(entry, {}).get("cluster_ids", [])]
            if len(candidates) == 1:
                quota_id = candidates[0]
            elif candidates:
                notes.append("Уточните квоту: " + ", ".join(candidates) + ".")
                clarify = True
            else:
                notes.append("Квота для выбранного кластера недоступна в демо.")
        quota = self.quota(user, quota_id)
        if quota_question and quota_id:
            if quota and cluster is not None and cluster not in quota["cluster_ids"]:
                notes.append("Квота не применяется к выбранному кластеру.")
            else:
                cards.append(self.quota_card(quota_id, quota))

        if "продл" in question and cluster in (5, 6):
            explicit_amounts = [decimal(value) for value in GPU_HOURS.findall(question)]
            extra = re.search(rf"добав\w*\s+({NUMBER})", question)
            if len(explicit_amounts) == 1 and extra and decimal(extra[1]) > 0:
                explicit_amounts.append(decimal(extra[1]))
            if len(explicit_amounts) == 2 and min(explicit_amounts) > 0:
                total = sum(explicit_amounts)
                notes.append(f"Сумма первоначального объёма и продления: {display(total)} GPU-ч.")
                applicable = quota or (self.quota(user, "QPUBLIC56") if quota_id is None else None)
                cap = applicable["hard_cap_gpu_hours"] if applicable else None
                if cap is not None:
                    outcome = "превышен" if total > decimal(cap) else "не превышен"
                    notes.append(f"Демонстрационный жёсткий предел {display(cap)} GPU-ч {outcome}.")
            chunks.append(self.knowledge.select("extension"))

        calculation_notes, calculation_clarify = calculation(session, question)
        notes.extend(calculation_notes)
        clarify = clarify or calculation_clarify

        if not item and re.search(r"когда\s+(?:запуст|старт)|почему\s+жду|статус\s+заяв", question):
            notes.append("Укажите идентификатор вашей заявки.")
            clarify = True

        if (not cards and not notes) or re.search(r"продл|вытесн|правил|автоодобр|приоритет|простои|простое", question):
            chunks.extend(self.knowledge.search(question))
        return self.finish(message, notes, cards, chunks, clarify, generation=not (item or cards or notes))
