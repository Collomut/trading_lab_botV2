"""Read an auditable, data-only tree model with no runtime ML dependency."""

import json
from math import isfinite
from pathlib import Path

from paperdesk.strategy import FEATURES


class Model:
    def __init__(self, path=None):
        self.document = json.loads(Path(path or Path(__file__).with_name("model.json")).read_text(encoding="utf-8"))
        if self.document["format"] != 1 or self.document["features"] != list(FEATURES):
            raise ValueError("Incompatible AI model")
        self.baseline = float(self.document["baseline"])
        self.threshold = float(self.document["threshold"])
        if not isfinite(self.baseline) or not isfinite(self.threshold) or self.threshold < 0:
            raise ValueError("Invalid AI model score settings")
        self.trees = self.document["trees"]

    def score(self, vector):
        value = self.baseline
        for nodes in self.trees:
            node = nodes[0]
            while len(node) == 5:
                feature, split, left, right, _ = node
                node = nodes[left if vector[feature] <= split else right]
            value += node[0]
        if not isfinite(value):
            raise ValueError("Invalid AI model score")
        return value
