import hashlib
import logging
import math
import re
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent
WORD = re.compile(r"[а-яa-z0-9]+", re.I)
STOP = set("как что это где когда если для или кто мне мы на по из в и ли не а о с к у я бы то при до за через gpu".split())


def words(text):
    return [word for word in WORD.findall(text.lower().replace("ё", "е")) if word not in STOP]


class Knowledge:
    def __init__(self, directory=ROOT):
        self.chunks = []
        source_cache = {}
        for section in (directory / "knowledge.md").read_text(encoding="utf-8").split("## ")[1:]:
            header, body = section.strip().split("\n", 1)
            chunk_id, kind, locator, title, keywords = (value.strip() for value in header.split("|"))
            path = f"Приложения/BPMN/gpu_{kind}_to_be.bpmn"
            if path not in source_cache:
                content = (directory.parent / path).read_bytes()
                locators = {node.get("id") for node in ElementTree.fromstring(content).iter()}
                source_cache[path] = (locators, hashlib.sha256(content).hexdigest())
            locators, version = source_cache[path]
            if locator not in locators:
                logging.warning("Missing source locator %s in %s", locator, path)
                continue
            self.chunks.append({"id": chunk_id, "title": title, "text": body.strip(), "path": path,
                                "locator": locator, "process": "TO_BE", "version": version,
                                "keywords": words(keywords)})
        self.frequency = Counter(key for chunk in self.chunks for key in set(chunk["keywords"]))

    def search(self, question, limit=4):
        query = set(words(question))
        ranked = []
        for chunk in self.chunks:
            matches = {key for key in chunk["keywords"] if any(
                token == key or len(key) >= 3 and token.startswith(key) for token in query
            )}
            score = sum(math.log(1 + len(self.chunks) / (1 + self.frequency[key])) for key in matches)
            if score:
                ranked.append((score, chunk))
        ranked.sort(key=lambda item: item[0], reverse=True)
        return [chunk for score, chunk in ranked[:limit] if score >= ranked[0][0] * 0.60]

    def select(self, chunk_id):
        return next((chunk for chunk in self.chunks if chunk["id"] == chunk_id), None)
