#!/usr/bin/env python3
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Based on PrepperCache, Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Add Field Cache dashboard tags to the local Kiwix library index.

import os
from pathlib import Path
import re
import sys
import tempfile
import xml.etree.ElementTree as ET


MEDICAL = re.compile(
    r"^(?:zimgit-medicine|nhs\.uk_en_medicines|wwwnc\.cdc\.gov|medlineplus\.gov|"
    r"fas-military-medicine|wikem|mdwiki|librepathology|libretexts\.org_en_med|"
    r"medicalsciences\.stackexchange\.com|ted_mul_tedmed|wikipedia_[a-z]+_medicine)(?:[_\.]|$)"
)
TOPIC_PATTERNS = {
    "fieldcache-survival-shelter": (
        r"zimgit-(?:post-disaster|survival|shelter|knots)|(?:www\.)?ready\.gov|"
        r"canadian[-_]prep(?:per)?_(?:en_)?(?:winterprepping|bugoutroll|bugoutconcepts)|"
        r"urban-prepper|appropedia|cd3wdproject\.org|wikipedia_[a-z]+_knots"
    ),
    "fieldcache-repair": r"ifixit|restarters|(?:diy|mechanics|woodworking)\.stackexchange\.com",
    "fieldcache-communication": (
        r"ham\.stackexchange\.com|repeaterbook|zimgit-(?:radio|communications?)|"
        r"emcomm-ham-wiki|emcomm ham radio encyclopedia"
    ),
    "fieldcache-power-energy": (
        r"appropedia|(?:sustainability|electronics)\.stackexchange\.com|100r\.co|"
        r"cd3wdproject\.org|solar\.lowtechmagazine\.com|zimgit-(?:power|energy)"
    ),
    "fieldcache-food-water": (
        r"zimgit-(?:food-preparation|water)|foss\.cooking|based\.cooking|"
        r"(?:cooking|gardening)\.stackexchange\.com|gutenberg_en_lcc-s|"
        r"canadian[-_]prep(?:per)?_(?:en_)?preppingfood"
    ),
}
TOPICS = {tag: re.compile(rf"^(?:{pattern})(?:[_\.]|$)") for tag, pattern in TOPIC_PATTERNS.items()}
# Books whose file names the patterns above do not know (the Field Cache
# manuals, for example) join a dashboard topic through their own subject tags.
TOPIC_SUBJECT_TAGS = {
    "fieldcache-survival-shelter": {"survival", "shelter", "mountaineering", "navigation"},
    "fieldcache-communication": {"radio", "communications"},
    "fieldcache-food-water": {"water", "food", "food-water"},
    "fieldcache-repair": {"tools", "repair"},
    "fieldcache-power-energy": {"electricity", "power", "energy"},
}
MANAGED_TAGS = {"fieldcache-medical", "fieldcache-sustainment", *TOPICS}
# Kiwix fills its category drop-down from a "_category:<name>" tag. Books that
# ship without one get a category from their other tags; the first match wins.
CATEGORY_RULES = (
    ("medical", {"fieldcache-medical", "medical", "medicine"}),
    ("navigation", {"navigation"}),
    ("mountaineering", {"mountaineering"}),
    ("survival", {"fieldcache-survival-shelter", "survival"}),
    ("communications", {"fieldcache-communication", "radio", "communications"}),
    ("repair", {"fieldcache-repair"}),
    ("power", {"fieldcache-power-energy"}),
    ("food-water", {"fieldcache-food-water"}),
    ("manuals", {"manuals"}),
)


def category_for(tags: list[str]) -> str | None:
    if any(tag.startswith("_category:") for tag in tags):
        return None
    present = set(tags)
    for category, triggers in CATEGORY_RULES:
        if present & triggers:
            return category
    return None


def tag_library(path: Path) -> None:
    tree = ET.parse(path)
    for book in tree.getroot().findall("book"):
        name = book.get("name", "").lower()
        tags = [tag for tag in book.get("tags", "").split(";") if tag and tag not in MANAGED_TAGS]
        if MEDICAL.match(name) or "medical" in tags or "medicine" in tags:
            tags.append("fieldcache-medical")
        subjects = set(tags)
        tags.extend(
            tag
            for tag, pattern in TOPICS.items()
            if pattern.match(name) or subjects & TOPIC_SUBJECT_TAGS.get(tag, set())
        )
        category = category_for(tags)
        if category:
            tags.append(f"_category:{category}")
        book.set("tags", ";".join(tags))

    # Replace the index atomically so readers never encounter a partial XML file.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            tree.write(output, encoding="utf-8", xml_declaration=True)
            output.flush()
            os.chmod(temporary, path.stat().st_mode & 0o777)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    tag_library(Path(sys.argv[1]))
