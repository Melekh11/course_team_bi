import json
import logging
import re
from decimal import Decimal, ROUND_HALF_UP, localcontext

from .knowledge import Knowledge, ROOT
from .model import Model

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
GPU_HOURS = re.compile(rf"({NUMBER})\s*gpu\s*[-‐–]\s*ч(?:ас(?:а|ов)?)?\b", re.I)
FOLLOWUP = re.compile(
    r"статус|когда\s+(?:запуст|старт)|ровно|\bжд[еёу]|мо[яей]\s+заяв|почему\s+(?:отказ|откл)",
    re.I,
)
UNAVAILABLE = "Заявка недоступна или не найдена."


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


def card(title, fields, as_of=None):
    return {"title": title, "fields": fields, "as_of": as_of}


def response(answer="", cards=None, sources=None, clarify=False):
    return {"answer": answer, "cards": cards or [], "sources": sources or [],
            "needs_clarification": clarify}


class Chat:
    def __init__(self, data=None, knowledge=None, model=None):
        self.data = data if data is not None else json.loads((ROOT / "demo.json").read_text(encoding="utf-8"))
        self.knowledge = knowledge if knowledge is not None else Knowledge()
        self.model = model if model is not None else Model()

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

    def answer(self, session, message):
        user_id = session["user_id"]
        user = self.data["users"][user_id]
        question = message.lower().replace("ё", "е")
        request_ids = list(dict.fromkeys(re.findall(r"\bREQ-\d{1,16}\b", message.upper())))
        if len(request_ids) > 1:
            session.pop("request_id", None)
            return response("Уточните один идентификатор заявки.", clarify=True)

        explicit_id = request_ids[0] if request_ids else None
        if explicit_id:
            session.pop("request_id", None)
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

        cluster_match = re.search(r"кластер[а-я]*\s*(?:№\s*)?(\d+)", question)
        model_match = re.search(r"\b(?:[ahvl]\d{2,4}|rtx\s*\d{4})\b", question)
        quota_match = re.search(r"\bq(?:[ab]\d+|public\d+)\b", question)
        cluster = int(cluster_match[1]) if cluster_match else (item["cluster_id"] if item else None)
        gpu_model = model_match[0].upper() if model_match else (item["gpu_model"] if item else None)
        quota_id = quota_match[0].upper() if quota_match else (item["quota_id"] if item else None)
        notes, cards, chunks = [], [], []
        clarify = False

        if item:
            cards.append(self.status_card(request_id, item))
            if item["status"] == "queued" and cluster in user["allowed_cluster_ids"] and gpu_model:
                cards.append(self.capacity(cluster, gpu_model, item["gpu_count"]))
                notes.append("Снимок свободных GPU не гарантирует запуск.")
            if item["reason_code"] in {"HARD_CAP_EXCEEDED", "AUTO_THRESHOLD_REACHED"}:
                chunks.append(self.knowledge.select("approval"))

        asks_capacity = re.search(r"свобод|наличие|доступн\w*\s+gpu|есть ли\s+gpu", question)
        if asks_capacity or (model_match and re.search(r"сколько|имеется|есть ли", question)):
            if cluster is None or gpu_model is None:
                notes.append("Уточните кластер и модель GPU.")
                clarify = True
            elif cluster not in user["allowed_cluster_ids"]:
                notes.append("Данные по этому кластеру недоступны для выбранного профиля.")
            elif not any(entry["title"] == "Доступность GPU по снимку" for entry in cards):
                cards.append(self.capacity(cluster, gpu_model))
                notes.append("Снимок свободных GPU не гарантирует запуск.")

        quota_question = bool(quota_match or re.search(r"остат\w*\s+(?:по\s+)?квот|хватит\s+(?:ли\s+)?квот", question))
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

        intervals = [(decimal(count), decimal(duration or 1), unit)
                     for count, duration, unit in INTERVAL.findall(question)]
        if intervals:
            if any(count <= 0 or count % 1 or duration <= 0 for count, duration, _ in intervals):
                return response("Укажите целое положительное число GPU и положительную длительность.", clarify=True)
            hours = [(count, duration / 60 if unit.startswith("мин") else duration)
                     for count, duration, unit in intervals]
            total = sum(count * duration for count, duration in hours)
            formula = " + ".join(f"{display(count)} × {display(duration)}" for count, duration in hours)
            title = "Расход по интервалам" if re.search(r"спиш|расход|выделили", question) else "Запрошено"
            notes.append(f"{title}: {formula} = {display(total)} GPU-ч.")
            reserve_match = re.search(rf"резерв\w*\s+(?:в\s+)?({NUMBER})\s*gpu", question)
            if reserve_match and decimal(reserve_match[1]) >= total:
                notes.append(f"Неиспользованный резерв: {display(decimal(reserve_match[1]) - total)} GPU-ч.")
        elif re.search(r"посчит|рассчита|сколько\s+(?:нужно|спиш)", question):
            notes.append("Уточните длительность в минутах или часах."
                         if re.search(rf"{NUMBER}\s*gpu\b", question)
                         else "Уточните число GPU и длительность.")
            clarify = True

        if not item and re.search(r"когда\s+(?:запуст|старт)|почему\s+жду|статус\s+заяв", question):
            notes.append("Укажите идентификатор вашей заявки.")
            clarify = True

        if (not cards and not notes) or re.search(r"продл|вытесн|правил|автоодобр|приоритет|простои|простое", question):
            chunks.extend(self.knowledge.search(question))
        chunks = list({chunk["id"]: chunk for chunk in chunks if chunk}.values())[:4]
        return self.finish(message, notes, cards, chunks, clarify, generation=not (item or cards or notes))
