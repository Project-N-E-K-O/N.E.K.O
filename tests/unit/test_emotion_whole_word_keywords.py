# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Russian "glad" counts in every form, and only as a word of its own."""

from __future__ import annotations

import pytest

from main_routers.system_router.emotion import _infer_emotion_from_text


@pytest.mark.parametrize("text", [
    "Рад тебя видеть!", "Я так рад", "Я так рада", "Мы рады",
    "Я окончанию учёбы рада!", "Я хотя бы рада, что ты здесь",
])
def test_glad_is_happy_in_every_form(text):
    assert _infer_emotion_from_text(text) == ("happy", 1)


@pytest.mark.parametrize("text", [
    "Я не рад", "Я совсем не рада", "радаじゃない",
    "На улице тридцать градусов", "Парад начнётся в полдень", "Включи радио", "Увімкни радіо", "Я страдаю", "Вот твоя награда", "Все награды твои",
])
def test_negated_or_part_of_another_word_is_not(text):
    assert _infer_emotion_from_text(text)[0] is None


@pytest.mark.parametrize("form", ["был бы рад", "была бы рада", "были бы рады", "бы рад", "бы рада"])
def test_would_be_glad_does_not_outweigh_sadness(form):
    assert _infer_emotion_from_text(f"Я {form} помочь, но мне грустно") == ("sad", 1)
