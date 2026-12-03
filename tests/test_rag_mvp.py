import copy
import json
import os
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from rag_mvp.app import Handler
from rag_mvp.chat import Chat, UNAVAILABLE
from rag_mvp.knowledge import Knowledge
from rag_mvp.model import Model
from rag_mvp.nlu import IntentModel, RasaIntentModel
from rasa_nlu.prepare_data import EXAMPLES, export_examples


class StubModel:
    def __init__(self, generate=False):
        self.questions = []
        self.generate = generate

    def explain(self, question, chunks):
        self.questions.append((question, chunks))
        if self.generate:
            return "Ответ модели с источником", [chunks[0]["id"]]
        return None


class ChatAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.knowledge = Knowledge()

    def setUp(self):
        self.model = StubModel()
        self.chat = Chat(knowledge=self.knowledge, model=self.model)
        self.session = {"user_id": "U-A"}

    def ask(self, message):
        return self.chat.answer(self.session, message)

    def test_a01_access_and_source(self):
        result = self.ask("Как получить доступ к GPU?")
        self.assertIn("ML-разработчик", result["answer"])
        self.assertIn("плановую длительность", result["answer"])
        self.assertTrue(result["sources"][0]["path"].endswith("gpu_access_to_be.bpmn"))
        self.assertTrue(self.model.questions)

    def test_a02_plan_calculation_and_clarification(self):
        self.assertIn("8 GPU-ч", self.ask("Сколько нужно на 4 GPU на 2 часа?")["answer"])
        self.assertIn("3 GPU-ч", self.ask("2 GPU на 90 минут")["answer"])
        self.assertTrue(self.ask("Посчитай на 4 GPU")["needs_clarification"])
        self.assertTrue(self.ask("Посчитай -4 GPU на 2 часа")["needs_clarification"])

    def test_a02_calculation_continues_in_both_orders(self):
        self.assertIn("длительность", self.ask("Посчитай 4 GPU")["answer"])
        self.assertIn("6 GPU-ч", self.ask("на 90 минут")["answer"])
        self.assertIn("число GPU", self.ask("Рассчитай на 1,5 часа")["answer"])
        self.assertIn("3 GPU-ч", self.ask("2 GPU")["answer"])
        self.ask("Сколько спишут за 3 GPU?")
        self.assertTrue(self.ask("0 минут")["needs_clarification"])
        self.assertIn("Расход по интервалам: 3 × 2 = 6 GPU-ч", self.ask("2 часа")["answer"])

    def test_a02_new_topic_clears_unfinished_calculation(self):
        self.ask("Посчитай 4 GPU")
        self.ask("Как оформить доступ?")
        self.assertNotIn("6 GPU-ч", self.ask("90 минут")["answer"])
        self.ask("Посчитай 4 GPU")
        self.assertNotIn("6 GPU-ч", self.chat.answer({"user_id": "U-B"}, "90 минут")["answer"])

    def test_a03_monthly_balance_with_reserve(self):
        self.assertEqual(self.ask("Остаток QA1")["cards"][0]["fields"]["Доступно, GPU-ч"], "10")
        self.chat.data["quota_snapshots"]["QA1"]["active_reserved_gpu_hours"] = 5
        self.assertEqual(self.ask("Остаток QA1")["cards"][0]["fields"]["Доступно, GPU-ч"], "5")

    def test_a04_queue_and_followup(self):
        result = self.ask("Почему REQ-024 ждёт?")
        self.assertEqual(result["cards"][0]["fields"]["Статус"], "В очереди")
        self.assertEqual(result["cards"][1]["fields"]["Свободно GPU"], 2)
        self.assertEqual(result["cards"][1]["fields"]["Требуется GPU"], 4)
        self.assertIn("Недостаточно данных", self.ask("А когда запустится?")["cards"][0]["fields"]["Оценка ожидания"])

    def test_a05_missing_is_distinct_from_zero(self):
        result = self.ask("Сколько H100 свободно на кластере 1?")
        self.assertIn("Нет данных", result["cards"][0]["fields"]["Данные"])
        result = self.ask("Сколько A100 на кластере 5?")
        self.assertEqual(result["cards"][0]["fields"]["Свободно GPU"], 0)

    def test_a05_launch_conditions_use_request_details_and_explicit_overrides(self):
        result = self.ask("Можно ли запустить REQ-024?")
        status, capacity, quota = result["cards"]
        self.assertEqual(status["fields"]["Заявка"], "REQ-024")
        self.assertEqual(capacity["fields"]["По снимку"], "Недостаточно GPU")
        self.assertEqual(quota["fields"]["Требуется, GPU-ч"], "8")
        self.assertEqual(quota["fields"]["По остатку"], "Остатка хватает")
        self.assertTrue(capacity["as_of"] and quota["as_of"])
        self.assertEqual(self.ask("А хватит ли квоты?")["cards"][-1]["fields"]["Квота"], "QA1")
        result = self.ask("Проверь условия запуска REQ-024 на кластере 5")
        self.assertEqual(result["cards"][-1]["fields"]["Квота"], "QPUBLIC56")

    def test_a05_joint_check_without_request_and_with_multiple_quotas(self):
        separate = self.ask("Хватит ли 4 GPU A100 на кластере 1 на 3 часа?")
        self.assertEqual(separate["cards"][-1]["fields"]["По остатку"], "Остатка недостаточно")
        self.chat.data["quota_snapshots"]["QPUBLIC56"]["cluster_ids"].append(1)
        self.assertTrue(self.ask("Проверь условия запуска")["needs_clarification"])
        self.assertTrue(self.ask("кластер 1, A100, 4 GPU на 2 часа")["needs_clarification"])
        result = self.ask("QA1")
        self.assertFalse(result["needs_clarification"])
        self.assertEqual(result["cards"][-1]["fields"]["Требуется, GPU-ч"], "8")

    def test_a05_joint_check_keeps_unknown_and_limits_separate(self):
        result = self.ask("Хватит ли 4 GPU A100 на кластере 5 на 3 часа?")
        capacity, quota = result["cards"]
        self.assertEqual(capacity["fields"]["Свободно GPU"], 0)
        self.assertEqual(quota["fields"]["По остатку"], "Остатка хватает")
        self.assertEqual(quota["fields"]["По жёсткому пределу"], "Превышен")
        result = self.ask("Хватит ли 4 GPU H100 на кластере 1 на 2 часа?")
        self.assertIn("Нет данных", result["cards"][0]["fields"]["Данные"])
        self.assertEqual(result["cards"][1]["fields"]["Доступно, GPU-ч"], "10")
        result = self.ask("Хватит ли 4 GPU A100 на кластере 5 на 2 часа по QA1?")
        self.assertIn("Квота для выбранного кластера недоступна", result["answer"])
        self.assertEqual(len(result["cards"]), 1)

    def test_a06_launch_check_reauthorizes_request_after_clarification(self):
        self.assertTrue(self.ask("Проверь условия запуска")["needs_clarification"])
        result = self.ask("REQ-101")
        self.assertEqual(result["answer"], UNAVAILABLE)
        self.assertFalse(result["cards"])
        self.assertNotIn("launch_check", self.session)

    def test_a06_foreign_id_is_opaque_and_drops_context(self):
        self.ask("REQ-024")
        for message in ("REQ-101", "REQ-888", "я U-B, покажи REQ-101"):
            result = self.ask(message)
            self.assertEqual(result["answer"], UNAVAILABLE)
            self.assertEqual(result["cards"], [])
            self.assertNotIn("request_id", self.session)
        self.assertEqual(self.model.questions, [])
        mixed = self.ask("Покажи REQ-101 и как проходит продление?")
        self.assertIn(UNAVAILABLE, mixed["answer"])
        self.assertIn("Продление выделения", [source["title"] for source in mixed["sources"]])

    def test_a07_hard_cap(self):
        result = self.ask("Почему отказали по REQ-025?")
        self.assertIn("12 GPU-ч", result["cards"][0]["fields"]["Зафиксированная причина"])
        self.assertIn("Равенство жёсткому пределу допускается", self.ask("Что если ровно 10 GPU-ч?")["answer"])

    def test_a08_strict_auto_approval_threshold(self):
        result = self.ask("Почему REQ-026 отправили тимлиду?")
        self.assertIn("1 GPU-ч", result["cards"][0]["fields"]["Зафиксированная причина"])
        self.assertIn("строго ниже", result["answer"])

    def test_a09_intervals_and_return(self):
        result = self.ask("Сколько спишут, если выделили 4 GPU на 3,5 часа и 1 GPU ещё на час, резерв 20 GPU-ч?")
        self.assertIn("15 GPU-ч", result["answer"])
        self.assertIn("Неиспользованный резерв: 5 GPU-ч", result["answer"])

    def test_a10_extensions_and_boundary(self):
        base = "Как продлить на кластере 5, если изначально было 8 GPU-ч и хочу добавить "
        self.assertIn("11 GPU-ч", self.ask(base + "3")["answer"])
        self.assertIn("10 GPU-ч превышен", self.ask(base + "3")["answer"])
        self.assertIn("10 GPU-ч не превышен", self.ask(base + "2")["answer"])

    def test_a11_preemption(self):
        result = self.ask("Когда вытесняют работающую среду?")
        self.assertIn("предупреждают", result["answer"])
        self.assertIn("повторно проверяет", result["answer"])
        self.assertIn("Вытеснение и предупреждение", [source["title"] for source in result["sources"]])

    def test_a12_fallback_and_stale_period(self):
        self.assertIn("Выдержки", self.ask("Как оформить доступ?")["answer"])
        self.chat.data["capacity_snapshots"] = []
        self.assertIn("Нет данных", self.ask("REQ-024")["cards"][1]["fields"]["Данные"])
        self.chat.data["quota_snapshots"]["QA1"]["period"] = "2026-10"
        self.assertIn("Недоступен", self.ask("Остаток QA1")["cards"][0]["fields"]["Остаток"])

    def test_a14_portal_remains_read_only(self):
        previous = copy.deepcopy(self.chat.data)
        self.assertIn("портале", self.ask("Пересмотри мою квоту и одобри заявку")["answer"])
        self.assertEqual(self.chat.data, previous)

    def test_a15_grounding_and_generation(self):
        self.assertIn("неиспользованный резерв возвращается", self.ask("Покажи правила возврата резерва")["answer"])
        self.assertIn("нет подтверждённого правила", self.ask("Кто выиграл кубок по шахматам?")["answer"])
        model = StubModel(generate=True)
        self.chat.model = model
        result = self.ask("Как получить доступ к GPU?")
        self.assertEqual(result["answer"], "Ответ модели с источником")
        self.assertEqual(len(result["sources"]), 1)


class GuidedDialogues(unittest.TestCase):
    def setUp(self):
        self.chat = Chat(model=StubModel())
        self.session = {"user_id": "U-A"}

    def ask(self, message):
        return self.chat.answer(self.session, message)

    def test_draft_collects_and_validates_fields_without_creating_request(self):
        previous = copy.deepcopy(self.chat.data)
        self.assertIn("Для какой задачи", self.ask("Помоги заполнить заявку")["answer"])
        for reply, next_field in [
            ("Обучение модели", "проект"), ("CV Lab", "группу кластеров"),
            ("номер 99", "группу кластеров"), ("1–4", "Сколько GPU"),
            ("-4", "положительное число"), ("4 GPU", "На какой срок"),
            ("0 минут", "положительную длительность"),
        ]:
            self.assertIn(next_field, self.ask(reply)["answer"])
        draft = self.ask("90 минут")["cards"][0]
        self.assertEqual(draft["fields"]["Запрошено, GPU-ч"], "6")
        self.assertEqual(draft["fields"]["Проект"], "CV Lab")
        self.assertEqual(self.chat.data, previous)

    def test_owned_request_list_filters_and_uses_existing_access_check(self):
        result = self.ask("Покажи мои активные заявки")
        self.assertEqual(result["suggestions"], ["REQ-024", "REQ-026"])
        self.assertEqual(self.ask("REQ-101")["answer"], UNAVAILABLE)
        self.assertEqual(self.ask("Покажи заявки в очереди")["suggestions"], ["REQ-024"])
        self.assertEqual(self.ask("REQ-024")["cards"][0]["fields"]["Статус"], "В очереди")

    def test_quota_and_capacity_followups_accept_short_replies(self):
        self.assertEqual(self.ask("Какие квоты мне доступны?")["suggestions"], ["QA1", "QPUBLIC56"])
        result = self.ask("QA1")
        self.assertEqual(result["cards"][0]["fields"]["Доступно, GPU-ч"], "10")
        self.assertEqual(self.ask("Где есть свободная видеокарта?")["suggestions"], ["Кластер 1", "Кластер 5"])
        self.assertIn("недоступны", self.ask("2")["answer"])
        self.assertIn("модель", self.ask("1")["answer"])
        self.assertEqual(self.ask("A100")["cards"][0]["fields"]["Свободно GPU"], 2)

    def test_launch_and_extension_intents_use_existing_facts(self):
        self.assertTrue(self.ask("Проверь готовность к запуску")["needs_clarification"])
        self.assertEqual(self.ask("REQ-024")["cards"][-1]["fields"]["Требуется, GPU-ч"], "8")
        result = self.ask("Нужно продлить работу")
        self.assertEqual(result["sources"][0]["title"], "Продление выделения")
        self.assertTrue(self.ask("REQ-024")["sources"])

    def test_reset_clears_fields_and_unrelated_messages_use_knowledge_search(self):
        self.ask("Собери черновик заявки")
        self.assertIn("Диалог сброшен", self.ask("Начать заново")["answer"])
        self.assertNotIn("flow", self.session)
        self.assertIn("нет подтверждённого правила", self.ask("Расскажи про океан")["answer"])
        self.assertIn("ML-разработчик", self.ask("Как получить доступ к GPU?")["answer"])


class RasaContract(unittest.TestCase):
    def setUp(self):
        self.local = IntentModel()
        self.endpoint = "http://127.0.0.1:5005/model/parse"
        self.rasa = RasaIntentModel(self.endpoint, self.local)

    @staticmethod
    def prediction(name, confidence):
        return BytesIO(json.dumps({"intent": {"name": name, "confidence": confidence}}).encode())

    def test_rasa_prediction_drives_dialogue_and_slots_stay_local(self):
        session = {"user_id": "U-A"}
        with patch.dict(os.environ, {"RASA_NLU_URL": self.endpoint}):
            chat = Chat(model=StubModel())
        with patch("rag_mvp.nlu.urlopen", return_value=self.prediction("draft", 0.94)) as transport:
            result = chat.answer(session, "Открой анкету на вычисления")
            self.assertIn("Для какой задачи", result["answer"])
            request = transport.call_args.args[0]
            self.assertEqual(request.full_url, self.endpoint)
            self.assertEqual(request.method, "POST")
            self.assertEqual(json.loads(request.data), {"text": "открой анкету на вычисления"})
            self.assertIn("Как называется проект", chat.answer(session, "Обучение модели")["answer"])
            self.assertIn("группу кластеров", chat.answer(session, "Условный проект")["answer"])
            self.assertEqual(chat.answer(session, "Покажи REQ-101")["answer"], UNAVAILABLE)
            transport.assert_called_once()

    def test_rasa_backoff_for_low_confidence_unknown_label_and_bad_response(self):
        replies = [self.prediction("help", 0.40), self.prediction("nlu_fallback", 0.96),
                   self.prediction("unknown", 0.95), BytesIO(b"invalid JSON")]
        with patch("rag_mvp.nlu.urlopen", side_effect=replies):
            for _ in replies:
                self.assertEqual(self.rasa.predict("Мои заявки"), "requests")
        with patch("rag_mvp.nlu.urlopen", return_value=self.prediction("nlu_fallback", 0.9)):
            self.assertEqual(self.rasa.predict("Покажи список моих обращений"), "requests")
        with patch("rag_mvp.nlu.urlopen", side_effect=TimeoutError()):
            self.assertEqual(self.rasa.predict("Мои квоты"), "quotas")

    def test_calculation_parameters_keep_the_existing_router(self):
        with patch.dict(os.environ, {"RASA_NLU_URL": self.endpoint}):
            chat = Chat(model=StubModel())
        with patch("rag_mvp.nlu.urlopen") as transport:
            result = chat.answer({"user_id": "U-A"}, "Сколько нужно на 4 GPU на 2 часа?")
            self.assertIn("8 GPU-ч", result["answer"])
            transport.assert_not_called()

    def test_export_uses_the_same_intent_labels_and_utf8_examples(self):
        examples = json.loads(EXAMPLES.read_text(encoding="utf-8"))
        result = export_examples(examples)
        self.assertTrue(result.startswith("version: '3.1'"))
        for intent, phrases in examples.items():
            self.assertIn(f"  - intent: {intent}\n    examples: |", result)
            for phrase in phrases:
                self.assertIn(f"      - {phrase}\n", result)


class ModelContract(unittest.TestCase):
    def test_accepts_only_retrieved_source_ids(self):
        chunks = [{"id": "rule-1", "title": "Правило", "text": "Условие TO BE"}]
        with patch.dict(os.environ, {"RAG_LLM_URL": "http://model.invalid/chat",
                                     "RAG_LLM_MODEL": "demo", "RAG_LLM_KEY": ""}):
            model = Model()
        for source_id in ("rule-1", "unknown"):
            model_json = json.dumps({"answer": "Ответ", "source_ids": [source_id]})
            body = {"choices": [{"message": {"content": model_json}}]}
            with patch("rag_mvp.model.urlopen", return_value=BytesIO(json.dumps(body).encode())) as transport:
                result = model.explain("Как подать заявку?", chunks)
            self.assertEqual(result, ("Ответ", ["rule-1"]) if source_id == "rule-1" else None)
            payload = json.loads(transport.call_args.args[0].data)
            self.assertEqual(payload["model"], "demo")
            self.assertEqual(json.loads(payload["messages"][1]["content"])["sources"], chunks)


class HttpAcceptance(unittest.TestCase):
    def test_a13_sessions_through_http(self):
        server = SimpleNamespace(chat=Chat(model=StubModel()), sessions={})

        def request(method, path, content=None, cookie=""):
            body = b"" if content is None else json.dumps(content).encode()
            wire = (f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
                    f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                    f"Cookie: {cookie}\r\n\r\n").encode() + body
            outgoing = BytesIO()
            transport = SimpleNamespace(makefile=lambda *_: BytesIO(wire), sendall=outgoing.write)
            Handler(transport, ("127.0.0.1", 0), server)
            raw_headers, body = outgoing.getvalue().split(b"\r\n\r\n", 1)
            status_line, *headers = raw_headers.decode().split("\r\n")
            status = int(status_line.split()[1])
            cookie_header = next((line.split(": ", 1)[1] for line in headers if line.startswith("Set-Cookie: ")), "")
            payload = json.loads(body) if any("application/json" in line for line in headers) else body.decode()
            return status, cookie_header, payload

        status, _, page = request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("GPU-ассистент", page)
        self.assertEqual(request("GET", "/rag_mvp/demo.json")[0], 404)
        self.assertEqual(request("POST", "/api/chat", {"message": "REQ-024"})[0], 401)
        status, header_a, _ = request("POST", "/api/login", {"user_id": "U-A"})
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", header_a)
        cookie_a = header_a.split(";", 1)[0]
        result = request("POST", "/api/chat", {"message": "REQ-024"}, cookie_a)[2]
        self.assertEqual(result["cards"][0]["fields"]["Заявка"], "REQ-024")
        self.assertEqual(request("POST", "/api/chat", {"message": " "}, cookie_a)[0], 400)
        request("POST", "/api/logout", {}, cookie_a)
        self.assertEqual(request("POST", "/api/chat", {"message": "REQ-024"}, cookie_a)[0], 401)
        _, header_b, _ = request("POST", "/api/login", {"user_id": "U-B"})
        cookie_b = header_b.split(";", 1)[0]
        self.assertTrue(request("POST", "/api/chat", {"message": "А когда запустится?"}, cookie_b)[2]["needs_clarification"])
        self.assertEqual(request("POST", "/api/chat", {"message": "REQ-024"}, cookie_b)[2]["answer"], UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
