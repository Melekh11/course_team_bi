import json
import logging
import math
import os
from collections import Counter
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .knowledge import ROOT, words

MIN_SIMILARITY = 0.68
MIN_MARGIN = 0.10
RASA_MIN_CONFIDENCE = 0.65


def features(message):
    stems = (word[:5] for word in words(message))
    return Counter("заяв" if stem.startswith("заяв") or stem == "обращ" else stem for stem in stems)


class IntentModel:
    """Classify short Russian utterances using weighted examples."""

    def __init__(self):
        examples = json.loads((ROOT / "intents.json").read_text(encoding="utf-8"))
        self.intent_names = frozenset(examples)
        documents = [(name, features(example)) for name, phrases in examples.items() for example in phrases]
        frequency = Counter(word for _, document in documents for word in document)
        self.weights = {word: 1 + math.log((len(documents) + 1) / (count + 1))
                        for word, count in frequency.items()}
        self.examples = [(name, document, self.vector(document)) for name, document in documents]

    def vector(self, document):
        weighted = {word: count * self.weights.get(word, 2.0) for word, count in document.items()}
        norm = math.sqrt(sum(value ** 2 for value in weighted.values()))
        return {word: value / norm for word, value in weighted.items()} if norm else {}

    def predict(self, message):
        document = features(message)
        vector = self.vector(document)
        scores = {}
        for name, sample, sample_vector in self.examples:
            common = document.keys() & sample.keys()
            if document != sample and len(common) < 2:
                continue
            score = sum(vector[word] * sample_vector[word] for word in common)
            scores[name] = max(score, scores.get(name, 0.0))
        ranked = sorted(scores, key=scores.get, reverse=True)
        if not ranked or scores[ranked[0]] < MIN_SIMILARITY:
            return None
        if len(ranked) > 1 and scores[ranked[0]] - scores[ranked[1]] < MIN_MARGIN:
            return None
        return ranked[0]


class RasaIntentModel:
    """Use an optional Rasa NLU server with the existing local fallback."""

    def __init__(self, endpoint, fallback):
        self.endpoint = endpoint
        self.fallback = fallback

    def predict(self, message):
        try:
            request = Request(
                self.endpoint,
                data=json.dumps({"text": message}, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=1.5) as result:
                intent = json.load(result)["intent"]
            name = intent["name"]
            confidence = intent["confidence"]
            if (isinstance(name, str) and name in self.fallback.intent_names
                    and type(confidence) in (int, float)
                    and RASA_MIN_CONFIDENCE <= confidence <= 1):
                logging.info("nlu backend=rasa intent=%s confidence=%.2f", name, confidence)
                return name
        except HTTPError as error:
            error.close()
            logging.warning("Rasa NLU HTTP error: %s", error.code)
        except (OSError, ValueError, KeyError, TypeError):
            logging.warning("Rasa NLU response unavailable")
        return self.fallback.predict(message)


def configured_model(local_model):
    endpoint = os.environ.get("RASA_NLU_URL", "").strip()
    if endpoint:
        return RasaIntentModel(endpoint, local_model)
    return local_model
