"""Seam S3 — the five vocabularies the platform ships.

A vocabulary says what a subject's own words call each of the forty canonical terms. ``User``
is the person signed in to the platform in every one of them, and no other term is ever
labelled with that word.

The four alias packs say the same words as the console's own copies of them, at the same
versions: the console labels things with its copy before the gateway answers, and of two
vocabularies offered under one id it shows the one with the greater version.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from presets_examples.venues import CANONICAL_TERMS, build_builtin_terminology_profiles
from wsim.contracts import TerminologyProfile, sha256_canonical, term_key
from wsim.store.twin_store import TwinStore

PACKS = ("canonical", "campus-binjiang", "lab-workbench", "subject-4-3gpp", "high-speed-hetero")
#: The four alias packs of the design's terminology table. Each was corrected after a gateway had
#: seeded the words first read from the table, and carries a version of its own for that.
ALIAS_PACKS = PACKS[1:]

#: The word for the signed-in human in English, standing on its own, in any letter case.
STANDALONE_USER = re.compile(r"(?<![a-z])users?(?![a-z])")

REPOSITORY = Path(__file__).resolve().parents[2]
#: Where the console keeps its own copy of each vocabulary, with which it labels things before
#: the gateway answers.
CONSOLE_PROFILES = REPOSITORY / "web" / "src" / "twin" / "terminology" / "builtinProfiles.ts"
#: The glossary, whose lists of names to avoid every vocabulary is read against.
GLOSSARY = REPOSITORY / "GLOSSARY.md"

#: One vocabulary as the console's source writes it: its id, version, name and description, then
#: the block of its aliases.
_CONSOLE_PROFILE = re.compile(
    r'profile_id: "(?P<profile_id>[^"]+)",\s*version: "(?P<version>[^"]+)",\s*'
    r'name: "(?P<name>[^"]+)",\s*description: "(?P<description>[^"]*)",\s*'
    r"aliases: \{(?P<aliases>.*?)\n {4}\},",
    re.DOTALL,
)
#: One term's labels as the console's source writes them: a key in double quotes, and a list of
#: strings.
_CONSOLE_ALIASES = re.compile(r'"(?P<key>[^"]+)": \[(?P<labels>[^\]]*)\]')


def console_profiles() -> dict[str, TerminologyProfile]:
    """The vocabularies the console ships, read from its source and kept as the contract keeps a
    vocabulary: each term under its key and each label in the normal form NFKC."""
    profiles: dict[str, TerminologyProfile] = {}
    for block in _CONSOLE_PROFILE.finditer(CONSOLE_PROFILES.read_text(encoding="utf-8")):
        aliases = {
            match["key"]: tuple(json.loads(f"[{match['labels']}]"))
            for match in _CONSOLE_ALIASES.finditer(block["aliases"])
        }
        profiles[block["profile_id"]] = TerminologyProfile(
            profile_id=block["profile_id"],
            version=block["version"],
            name=block["name"],
            description=block["description"],
            aliases=aliases,
        )
    return profiles


def avoided_names() -> set[str]:
    """Every name ``GLOSSARY.md`` says to avoid, in lower case and without the words in brackets
    that say why the name is avoided."""
    names: set[str] = set()
    glossary = GLOSSARY.read_text(encoding="utf-8")
    for words in re.findall(r"^_Avoid_: (.*)$", glossary, re.MULTILINE):
        for word in words.split(","):
            names.add(re.sub(r"\s*\(.*\)\s*$", "", word).strip().lower())
    return names


@pytest.fixture(scope="module")
def profiles() -> tuple[TerminologyProfile, ...]:
    return build_builtin_terminology_profiles()


def words_of(profile: TerminologyProfile, term: str) -> tuple[str, ...]:
    return profile.aliases[term_key(term)]


def test_five_vocabularies_are_shipped_in_a_fixed_order(
    profiles: tuple[TerminologyProfile, ...],
) -> None:
    assert [profile.profile_id for profile in profiles] == list(PACKS)
    assert [profile.name for profile in profiles] == [
        "平台规范",
        "滨江科创园",
        "实验室工作台",
        "课题四 / 3GPP",
        "高速异构",
    ]
    # The platform's own words were never corrected.
    assert profiles[0].version == "1.0.0"
    # Each alias pack was corrected after a gateway had seeded the words first read from the
    # design's table: it carries a version of its own, and the console shows it over the earlier.
    assert [profile.version for profile in profiles[1:]] == ["1.1.0"] * len(ALIAS_PACKS)


def test_there_are_forty_canonical_terms_and_every_vocabulary_covers_them_all(
    profiles: tuple[TerminologyProfile, ...],
) -> None:
    keys = [term_key(term) for term in CANONICAL_TERMS]

    assert len(CANONICAL_TERMS) == 40
    assert len(set(keys)) == 40, "two canonical terms that read as one key would overwrite"
    for profile in profiles:
        assert set(profile.aliases) == set(keys), profile.profile_id
        assert all(profile.aliases[key] for key in keys), profile.profile_id
        assert all(label.strip() for key in keys for label in profile.aliases[key])


def test_the_canonical_vocabulary_names_each_term_as_the_glossary_does(
    profiles: tuple[TerminologyProfile, ...],
) -> None:
    canonical = profiles[0]

    assert words_of(canonical, "Terminal Node") == ("Terminal Node (终端节点)",)
    assert words_of(canonical, "Base Station") == ("Base Station (基站)",)
    assert words_of(canonical, "Digital Twin") == ("Digital Twin (数字孪生)",)
    assert words_of(canonical, "Live Site") == ("Live Site (现场)",)
    assert words_of(canonical, "Twin Venue") == ("Twin Venue (孪生场所)",)
    assert words_of(canonical, "Coverage Field") == ("Coverage Field (覆盖场)",)
    assert words_of(canonical, "mob.waypoints.v1") == ("mob.waypoints.v1",)


def test_user_is_the_signed_in_human_in_every_vocabulary(
    profiles: tuple[TerminologyProfile, ...],
) -> None:
    by_pack = {profile.profile_id: profile for profile in profiles}

    # The word for the person signed in to the platform, as each subject says it.
    assert words_of(by_pack["canonical"], "User") == ("User (用户)",)
    for pack in ("campus-binjiang", "lab-workbench", "subject-4-3gpp"):
        assert words_of(by_pack[pack], "User") == ("登录操作员",), pack
    assert words_of(by_pack["high-speed-hetero"], "User") == ("平台用户",)


@pytest.mark.parametrize("pack", PACKS)
def test_nothing_but_the_signed_in_human_is_ever_called_a_user(pack: str) -> None:
    profile = next(p for p in build_builtin_terminology_profiles() if p.profile_id == pack)

    for key, labels in profile.aliases.items():
        if key == term_key("User"):
            continue
        for label in labels:
            assert "用户" not in label, (pack, key, label)
            assert not STANDALONE_USER.search(label.casefold()), (pack, key, label)


def test_a_terminal_has_a_different_name_in_each_subject_vocabulary(
    profiles: tuple[TerminologyProfile, ...],
) -> None:
    by_pack = {profile.profile_id: profile for profile in profiles}

    assert words_of(by_pack["campus-binjiang"], "Terminal Node")[0].startswith("终端")
    # No pack files `UE` for a terminal or `gNB` for a base station: the glossary asks the console
    # to avoid both. A serving cell is not a Cell Handover.
    assert words_of(by_pack["lab-workbench"], "Terminal Node") == ("机器狗", "AGV", "探针")
    assert words_of(by_pack["subject-4-3gpp"], "Terminal Node") == (
        "虚拟终端",
        "行人 A",
        "终端 B",
    )
    assert words_of(by_pack["high-speed-hetero"], "Base Station")[0] == "接入基站"
    assert words_of(by_pack["lab-workbench"], "Base Station") == ("发射分支", "RRU", "基站")
    assert words_of(by_pack["subject-4-3gpp"], "Cell Handover") == ("接入切换",)
    assert words_of(by_pack["high-speed-hetero"], "Cell Handover") == ("Event A3 切换",)


def test_a_vocabulary_says_the_same_words_as_the_console_s_own_copy_of_it() -> None:
    """The gateway seeds what the builder makes, and answers it under
    ``GET /api/v1/twin/terminology``; the console labels things with its own copy of a vocabulary
    until then, and beside it. The two are held to each other — the same words, in the same order,
    at the same version — so that the API cannot answer words the console has corrected."""
    console = console_profiles()

    assert set(console) >= set(PACKS), "the console's source holds no copy of a vocabulary"
    for built in build_builtin_terminology_profiles():
        copy = console[built.profile_id]
        assert (built.version, built.name, built.description) == (
            copy.version,
            copy.name,
            copy.description,
        ), built.profile_id
        keys = built.aliases.keys() | copy.aliases.keys()
        same = {key for key in keys if built.aliases.get(key) == copy.aliases.get(key)}
        differing = sorted(keys - same)
        assert not differing, f"{built.profile_id} says other words under {differing}"


@pytest.mark.parametrize("pack", ALIAS_PACKS)
def test_no_alias_pack_files_a_name_the_glossary_says_to_avoid(pack: str) -> None:
    """A subject's own word for a thing is kept where it names the thing, but not when it is a name
    the glossary lists as one to avoid: no pack files ``gNB`` for a base station or ``UE`` for a
    terminal, whatever a subject calls them."""
    profile = next(p for p in build_builtin_terminology_profiles() if p.profile_id == pack)
    avoided = avoided_names()

    assert avoided >= {"gnb", "ue"}, "the glossary no longer lists the names this reading is for"
    filed = [label.strip().lower() for labels in profile.aliases.values() for label in labels]
    assert [label for label in filed if label in avoided] == []


@pytest.mark.parametrize(
    ("pack", "term"),
    [
        ("campus-binjiang", "Live Site"),
        ("campus-binjiang", "Collected Data Asset"),
        ("campus-binjiang", "Job Pipeline"),
        ("subject-4-3gpp", "Live Site"),
        ("subject-4-3gpp", "Collected Data Asset"),
        ("subject-4-3gpp", "Job Pipeline"),
        ("subject-4-3gpp", "Realtime Ingest"),
    ],
)
def test_a_term_a_subject_has_no_own_word_for_keeps_the_canonical_one(
    profiles: tuple[TerminologyProfile, ...], pack: str, term: str
) -> None:
    """The design's table leaves these cells empty: there a subject says what the platform
    says."""
    by_pack = {profile.profile_id: profile for profile in profiles}

    assert words_of(by_pack[pack], term) == words_of(by_pack["canonical"], term)


def test_a_vocabulary_built_twice_is_one_document_with_one_digest() -> None:
    first = build_builtin_terminology_profiles()
    again = build_builtin_terminology_profiles()

    assert again == first
    assert [sha256_canonical(p) for p in again] == [sha256_canonical(p) for p in first]


def test_a_vocabulary_is_read_back_from_its_json_as_it_was_written(
    profiles: tuple[TerminologyProfile, ...],
) -> None:
    for profile in profiles:
        restored = TerminologyProfile.model_validate_json(profile.model_dump_json())

        assert restored == profile
        assert list(restored.aliases) == list(profile.aliases)


def test_a_vocabulary_is_stored_under_the_digest_of_its_content(
    twin: TwinStore, profiles: tuple[TerminologyProfile, ...]
) -> None:
    for profile in profiles:
        assert twin.save_terminology_profile(profile) == sha256_canonical(profile)
    listed = [record.profile.profile_id for record in twin.list_terminology_profiles()]

    assert listed == sorted(PACKS)
