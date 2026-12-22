"""Local, editable documentary-script drafts for the desktop studio.

This module deliberately uses no remote LLM: drafts are made from templates,
so a user's topic never leaves their computer and no API token is needed.
Factual drafts avoid asserting topic-specific facts and remind the author to
add sources before recording a finished documentary.
"""
from __future__ import annotations

import math
import random
import re
from typing import Any


TOPICS: tuple[dict[str, Any], ...] = (
    {"ru": "Тайны океанских глубин", "en": "Mysteries of the Deep Ocean", "keywords": ["deep ocean", "underwater world"]},
    {"ru": "Как рождаются вулканы", "en": "How Volcanoes Are Formed", "keywords": ["active volcano", "volcanic landscape"]},
    {"ru": "Будущее искусственного интеллекта", "en": "The Future of Artificial Intelligence", "keywords": ["artificial intelligence", "computer technology"]},
    {"ru": "Почему исчезают древние города", "en": "Why Ancient Cities Disappear", "keywords": ["ancient ruins", "abandoned city"]},
    {"ru": "Жизнь в космосе: мечта или реальность", "en": "Life in Space: Dream or Reality", "keywords": ["astronaut space", "planet surface"]},
    {"ru": "Как меняется климат Земли", "en": "How Earth's Climate Is Changing", "keywords": ["climate change", "earth landscape"]},
    {"ru": "Удивительные способности животных", "en": "Amazing Animal Abilities", "keywords": ["wild animals", "animal behavior"]},
    {"ru": "Откуда берутся полярные сияния", "en": "Where the Northern Lights Come From", "keywords": ["northern lights", "arctic night sky"]},
    {"ru": "Города будущего", "en": "The Cities of the Future", "keywords": ["future city", "urban architecture"]},
    {"ru": "Исследование затонувших кораблей", "en": "Exploring Sunken Ships", "keywords": ["shipwreck underwater", "ocean diver"]},
    {"ru": "Как устроен человеческий мозг", "en": "How the Human Brain Works", "keywords": ["human brain", "neuroscience research"]},
    {"ru": "Путь от идеи до изобретения", "en": "From an Idea to an Invention", "keywords": ["modern invention", "engineering workshop"]},
    {"ru": "Загадки пустынь", "en": "The Mysteries of Deserts", "keywords": ["desert landscape", "sand dunes"]},
    {"ru": "Как интернет изменил мир", "en": "How the Internet Changed the World", "keywords": ["internet technology", "computer network"]},
    {"ru": "Жизнь в самых холодных местах Земли", "en": "Life in Earth's Coldest Places", "keywords": ["polar research", "snow landscape"]},
    {"ru": "История письменности", "en": "The Story of Writing", "keywords": ["ancient writing", "historic manuscript"]},
    {"ru": "Тайны древних цивилизаций", "en": "Secrets of Ancient Civilizations", "keywords": ["ancient civilization", "archaeological ruins"]},
    {"ru": "Как создают видеоигры", "en": "How Video Games Are Made", "keywords": ["game development", "computer graphics"]},
    {"ru": "Путешествие капли воды", "en": "The Journey of a Drop of Water", "keywords": ["water cycle", "river landscape"]},
    {"ru": "Мир микроскопических организмов", "en": "The World of Microorganisms", "keywords": ["microscope biology", "laboratory science"]},
    {"ru": "Как люди осваивали Арктику", "en": "How People Explored the Arctic", "keywords": ["arctic expedition", "icebreaker ship"]},
    {"ru": "Будущее чистой энергетики", "en": "The Future of Clean Energy", "keywords": ["renewable energy", "wind turbines"]},
    {"ru": "Почему мы исследуем Марс", "en": "Why We Explore Mars", "keywords": ["mars rover", "planet exploration"]},
    {"ru": "Невидимая жизнь леса", "en": "The Hidden Life of a Forest", "keywords": ["forest wildlife", "woodland ecosystem"]},
    {"ru": "Как музыка влияет на эмоции", "en": "How Music Shapes Emotion", "keywords": ["music performance", "sound recording"]},
    {"ru": "Пластик и будущее океана", "en": "Plastic and the Future of the Ocean", "keywords": ["ocean pollution", "marine conservation"]},
    {"ru": "Путешествие по древнему Шёлковому пути", "en": "A Journey Along the Ancient Silk Road", "keywords": ["silk road", "historic caravan"]},
    {"ru": "Как роботы помогают людям", "en": "How Robots Help People", "keywords": ["service robot", "robotics laboratory"]},
)

CHAPTERS = {
    "ru": [
        "Вопрос, с которого всё начинается", "Контекст и главные понятия", "Как развивалась тема",
        "Как устроено явление", "Люди и последствия", "Что говорят источники",
        "Открытые вопросы", "Что может измениться", "Главный вывод",
    ],
    "en": [
        "The Question That Starts It All", "Context and Key Ideas", "How the Topic Developed",
        "How the Phenomenon Works", "People and Consequences", "What the Sources Say",
        "Open Questions", "What Could Change", "The Main Takeaway",
    ],
}

OPENERS = {
    "ru": [
        "У любой большой темы есть вопрос, который сначала кажется простым, а затем открывает целый мир.",
        "Иногда, чтобы увидеть привычное по-новому, достаточно остановиться и задать один точный вопрос.",
        "За коротким названием часто скрывается длинная история идей, решений и человеческого опыта.",
        "Сегодня мы отправимся не за громкой сенсацией, а за ясным пониманием одной важной темы.",
        "Представьте, что перед нами карта, на которой пока отмечена только одна точка.",
        "Любое исследование начинается с любопытства и готовности отличать наблюдение от догадки.",
    ],
    "en": [
        "Every big subject begins with a question that seems simple until it opens a much wider world.",
        "Sometimes a fresh view of the familiar begins with one careful question.",
        "Behind a short title there may be a long story of ideas, choices, and human experience.",
        "Today we are looking for understanding, not a dramatic claim without evidence.",
        "Imagine a map with only one point marked so far.",
        "Every inquiry begins with curiosity and a willingness to separate observation from assumption.",
    ],
}

BRIDGES = {
    "ru": [
        "Чтобы разобраться, сначала очертим границы темы «{topic}» и договоримся о значении ключевых слов.",
        "Важно смотреть на тему «{topic}» с нескольких сторон: контекст меняет смысл отдельных деталей.",
        "Следующий шаг — разложить сложный вопрос на части и понять, как они связаны между собой.",
        "Здесь полезно сравнивать версии, задавать уточняющие вопросы и отмечать, на чём основан каждый вывод.",
        "Попробуем пройти путь от общего представления к деталям, не перескакивая через недоказанные предположения.",
        "У каждого объяснения есть область, где оно работает, и граница, за которой нужны дополнительные данные.",
        "Отдельное наблюдение становится понятнее, когда мы видим, какую роль оно играет в общей картине.",
        "Спросим себя не только «что происходит?», но и «как мы можем это проверить?».",
        "Сопоставление точек зрения помогает заметить, какие вопросы уже получили ответ, а какие остаются открытыми.",
        "Чтобы не потерять нить, будем возвращаться к главному вопросу и связывать с ним каждую новую деталь.",
        "Полезно различать установленный факт, интерпретацию и прогноз: у каждого из них разная степень уверенности.",
        "Такой разбор не обещает мгновенного ответа, зато показывает, из каких шагов складывается обоснованный вывод.",
        "Если появляется противоречие, это повод проверить источники и определения, а не сразу выбрать удобную версию.",
        "В этой части важны не только отдельные элементы, но и связи, которые возникают между ними.",
        "Чем точнее сформулирован вопрос, тем проще понять, какие материалы помогут на него ответить.",
        "Мы можем мысленно представить несколько вариантов развития и сравнить, какие условия нужны для каждого.",
        "При дальнейшем изучении стоит фиксировать, что известно, что предположительно и что ещё предстоит проверить.",
        "Наблюдение за изменениями во времени помогает увидеть процесс, который невозможно понять по одному моменту.",
    ],
    "en": [
        "To understand the subject, first define its boundaries and agree on what the key terms mean.",
        "The context around a topic can change how each detail should be interpreted.",
        "The next step is to break a complex question into parts and see how they connect.",
        "Compare explanations, ask follow-up questions, and note what supports each conclusion.",
        "Move from the broad picture to the details without skipping over unverified assumptions.",
        "Every explanation has a range where it works and a boundary where more evidence is needed.",
        "A single observation becomes clearer when we understand its role in the wider picture.",
        "Ask not only what is happening, but also how we could check it.",
        "Comparing viewpoints shows which questions have answers and which remain open.",
        "To keep the story clear, connect each new detail to the central question.",
        "Separate established facts, interpretations, and forecasts; each carries a different level of certainty.",
        "This kind of analysis may not offer an instant answer, but it shows how a sound conclusion is built.",
        "A contradiction is a reason to review sources and definitions before choosing a convenient explanation.",
        "The connections between elements can matter just as much as the elements themselves.",
        "The more precise the question, the easier it is to identify useful evidence.",
        "Imagine several possible outcomes and compare the conditions each one would require.",
        "A careful draft should mark what is known, what is tentative, and what still needs checking.",
        "Looking at change over time can reveal a process that one isolated moment cannot show.",
    ],
}

STYLE_LINES = {
    "Документальный": {"ru": "Мы будем опираться на проверяемые материалы и спокойно обозначать границы знания.", "en": "We will rely on verifiable material and clearly mark the limits of what is known."},
    "Интригующий разбор": {"ru": "Каждый ответ открывает следующий вопрос, но интрига не заменяет доказательства.", "en": "Each answer can open another question, but suspense must never replace evidence."},
    "Научно-популярный": {"ru": "Сложные идеи будем объяснять простыми словами, сохраняя точность и важные оговорки.", "en": "We will explain complex ideas in plain language while keeping the important qualifications."},
}


def random_topic(language: str = "ru", rng: random.Random | None = None) -> dict[str, Any]:
    """Return a curated random topic and stock-search phrases."""
    language = "en" if language == "en" else "ru"
    topic = (rng or random).choice(TOPICS)
    return {"title": topic[language], "keywords": list(topic["keywords"])}


def _word_count(text: str) -> int:
    return len(re.findall(r"\b[\w'-]+\b", text, flags=re.UNICODE))


def generate_scenario(
    topic: str,
    *,
    minutes: int = 3,
    language: str = "ru",
    style: str = "Документальный",
    keywords: list[str] | None = None,
    words_per_minute: int = 140,
    rng: random.Random | None = None,
) -> list[dict[str, Any]]:
    """Create an editable documentary draft in the app's script.json format.

    It uses a local template engine, not a factual knowledge model. The draft
    deliberately avoids invented topic-specific claims and leaves sources empty.
    """
    title = " ".join(str(topic).split()).strip()
    if not title:
        raise ValueError("Введите тему сценария.")
    if isinstance(minutes, bool) or not 1 <= int(minutes) <= 20:
        raise ValueError("Длительность должна быть от 1 до 20 минут.")
    if language not in {"ru", "en"}:
        raise ValueError("Язык сценария должен быть ru или en.")
    if not 80 <= int(words_per_minute) <= 220:
        raise ValueError("Темп речи должен быть от 80 до 220 слов в минуту.")
    rng = rng or random.Random()
    text_key = "ru" if language == "ru" else "en"
    chapter_titles = CHAPTERS[text_key]
    scene_count = min(12, max(4, math.ceil(minutes * 0.65) + 2))
    target_words = int(minutes * words_per_minute)
    per_scene = math.ceil(target_words / scene_count)
    base_seconds, extra_seconds = divmod(minutes * 60, scene_count)
    phrases = list(BRIDGES[text_key])
    rng.shuffle(phrases)
    opener = rng.choice(OPENERS[text_key])
    style_line = STYLE_LINES.get(style, STYLE_LINES["Документальный"])[text_key]
    scenes: list[dict[str, Any]] = []

    for index in range(scene_count):
        chapter = chapter_titles[index % len(chapter_titles)]
        topic_ref = f"«{title}»" if language == "ru" else f'"{title}"'
        if index == 0:
            lines = [opener, f"В центре нашего фильма — тема {topic_ref}. Какие вопросы она поднимает и как подойти к ней без поспешных выводов?"]
        elif index == scene_count - 1:
            lines = [f"Мы прошли основные этапы разбора темы {topic_ref}.", "Теперь можно собрать наблюдения в вывод и обозначить, что ещё предстоит изучить." if language == "ru" else "Now we can bring the observations together and identify what still needs study."]
        else:
            lines = [f"В этой главе мы рассматриваем тему {topic_ref} через вопрос: {chapter.lower()}?" if language == "ru" else f"In this chapter, we explore {title} through the question: {chapter.lower()}?"]
        lines.append(style_line)
        cursor = (index * 3) % len(phrases)
        while _word_count(" ".join(lines)) < per_scene:
            sentence = phrases[cursor % len(phrases)]
            cursor += 1
            if sentence not in lines:
                lines.append(sentence)
            if cursor > len(phrases) * 2 and _word_count(" ".join(lines)) < per_scene:
                lines.extend([
                    (f"Возвращаясь к теме {topic_ref}, зададим ещё один проверочный вопрос: какие данные могли бы подтвердить это объяснение?" if language == "ru" else f"Returning to {title}, ask one more testable question: what evidence could support this explanation?"),
                    (f"Ответ зависит от контекста темы {topic_ref}, поэтому конкретные примеры и даты нужно сверить с надёжными источниками." if language == "ru" else f"The answer depends on the context of {title}, so specific examples and dates should be checked against reliable sources."),
                ])
                cursor = 0
        narration = "\n\n".join(lines)
        scenes.append({
            "id": f"scene_{index + 1:02d}",
            "chapter_title": chapter,
            "narration": narration,
            "search_keywords": list(keywords or ["documentary footage", "cinematic landscape"]),
            "min_duration_sec": base_seconds + (1 if index < extra_seconds else 0),
        })

    scenes[0].update({
        "title": title,
        "description": (f"Черновой сценарий на тему «{title}». Перед использованием проверь конкретные факты и добавь источники." if language == "ru" else f"Draft script about {title}. Verify specific facts and add sources before use."),
        "sources": [],
        "thumbnail_prompt": f"Cinematic documentary image about {title}",
        "language": language,
        "draft_note": "Сценарий создан локальным шаблонным генератором. Проверь факты и добавь источники перед публикацией." if language == "ru" else "Generated locally from templates. Verify facts and add sources before publication.",
    })
    return scenes
