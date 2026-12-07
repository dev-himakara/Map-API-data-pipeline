from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Pattern, Sequence, Set, Tuple
import yaml
import pandas as pd


DEFAULT_CATEGORY_PRIORITY: List[str] = [
    "Accommodation",
    "Food_Beverage",
    "Wellness",
    "Retail_Handicrafts",
    "Activity_Tour",
]


@dataclass(frozen=True)
class ClassificationDecision:
    """Result of evaluating whether a Google Place belongs to a target SME category."""

    accepted: bool
    target_category: str
    primary_sme_category: Optional[str]
    is_primary: bool
    reason: str
    primary_type: str
    types: Tuple[str, ...]


def _compile_keyword_pattern(keywords: Iterable[str]) -> Optional[Pattern[str]]:
    """Compiles a case-insensitive word-boundary regex for a sequence of keywords."""
    cleaned = [re.escape(str(k).strip()) for k in keywords if str(k).strip()]
    if not cleaned:
        return None
    # Sort longest-first so multi-word phrases match cleanly before single words
    cleaned.sort(key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(cleaned) + r")\b", flags=re.IGNORECASE)


def _extract_place_name(place: Dict[str, Any]) -> str:
    display_name = place.get("displayName", "")
    if isinstance(display_name, dict):
        return str(display_name.get("text", "") or "").strip()
    return str(display_name or "").strip()


class BusinessClassifier:
    """
    Config-driven Tier 1 classifier and filter for Google Places SME records.

    Uses `primaryType`, `types`, and word-boundary keyword rules to:
    1. Reject non-tourism businesses (e.g. supermarkets, pharmacies, hardware stores).
    2. Distinguish primary vs. secondary category memberships (`Is_Primary_Category`).
    3. Restrict multi-category assignments to valid, configured overlaps.
    """

    def __init__(
        self,
        category_mapping: Optional[Dict[str, Any]] = None,
        settings: Optional[Dict[str, Any]] = None,
        config_dir: Path = Path("config"),
    ):
        if category_mapping is None:
            cat_path = config_dir / "category_mapping.yaml"
            category_mapping = self._load_yaml_safe(cat_path)
        if settings is None:
            settings_path = config_dir / "settings.yaml"
            settings = self._load_yaml_safe(settings_path)

        self.category_mapping = category_mapping or {}
        self.settings = settings or {}

        priority = self.settings.get("category_priority") or DEFAULT_CATEGORY_PRIORITY
        self.category_priority: List[str] = list(priority)

        categories_cfg = self.category_mapping.get("categories", {})
        self._categories_cfg: Dict[str, Dict[str, Any]] = categories_cfg

        # Precompute lookup sets and compiled regexes per category
        self._primary_types: Dict[str, Set[str]] = {}
        self._ambiguous_types: Dict[str, Set[str]] = {}
        self._secondary_triggers: Dict[str, Set[str]] = {}
        self._excluded_primary_types: Dict[str, Set[str]] = {}
        self._include_patterns: Dict[str, Optional[Pattern[str]]] = {}
        self._exclude_patterns: Dict[str, Optional[Pattern[str]]] = {}

        for cat_name, cfg in categories_cfg.items():
            self._primary_types[cat_name] = {t.strip().lower() for t in cfg.get("primary_types", []) if t}
            self._ambiguous_types[cat_name] = {t.strip().lower() for t in cfg.get("ambiguous_primary_types", []) if t}
            self._secondary_triggers[cat_name] = {t.strip().lower() for t in cfg.get("secondary_trigger_types", []) if t}
            self._excluded_primary_types[cat_name] = {t.strip().lower() for t in cfg.get("excluded_primary_types", []) if t}
            self._include_patterns[cat_name] = _compile_keyword_pattern(cfg.get("name_include_keywords", []))
            self._exclude_patterns[cat_name] = _compile_keyword_pattern(cfg.get("name_exclude_keywords", []))

        global_excl = self.settings.get("validation", {}).get("exclusion_keywords", [])
        self._global_exclude_pattern: Optional[Pattern[str]] = _compile_keyword_pattern(global_excl)

        rules_cfg = self.category_mapping.get("classification_rules", {})
        self._allowed_secondary_pairs: Dict[str, Set[str]] = {
            k: set(v or []) for k, v in rules_cfg.get("allowed_secondary_pairs", {}).items()
        }

    @staticmethod
    def _load_yaml_safe(path: Path) -> Dict[str, Any]:
        if not path.exists():
            return {}
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def infer_primary_sme_category(
        self,
        primary_type: str,
        types: Sequence[str],
    ) -> Optional[str]:
        """
        Determines a place's primary SME category from `primaryType` first,
        falling back to `types` ordered by `category_priority` when `primaryType` is absent.
        """
        if primary_type:
            for cat in self.category_priority:
                if primary_type in self._primary_types.get(cat, set()):
                    return cat
            for cat, ptypes in self._primary_types.items():
                if primary_type in ptypes:
                    return cat
            # Structural fallback for Google cuisine-specific *_restaurant primary types
            if primary_type.endswith("_restaurant") and "Food_Beverage" in self._categories_cfg:
                return "Food_Beverage"
            return None

        if types:
            type_set = set(types)
            for cat in self.category_priority:
                if type_set & self._primary_types.get(cat, set()):
                    return cat
            for cat, ptypes in self._primary_types.items():
                if type_set & ptypes:
                    return cat

        return None

    def evaluate_place(self, place: Dict[str, Any], target_category: str) -> ClassificationDecision:
        """Evaluates whether `place` is valid for `target_category` and whether it is primary."""
        name = _extract_place_name(place)
        primary_type = str(place.get("primaryType") or "").strip().lower()
        types_list = [str(t).strip().lower() for t in (place.get("types") or []) if str(t).strip()]
        types_tuple = tuple(dict.fromkeys(types_list))

        # If category has no taxonomy rules configured (e.g., custom category in tests), accept
        if target_category not in self._categories_cfg:
            return ClassificationDecision(
                accepted=True,
                target_category=target_category,
                primary_sme_category=target_category,
                is_primary=True,
                reason="unconfigured_category_passthrough",
                primary_type=primary_type,
                types=types_tuple,
            )

        # 1. Hard reject if primaryType is explicitly excluded for this category
        if primary_type and primary_type in self._excluded_primary_types.get(target_category, set()):
            return ClassificationDecision(
                accepted=False,
                target_category=target_category,
                primary_sme_category=None,
                is_primary=False,
                reason="excluded_primary_type",
                primary_type=primary_type,
                types=types_tuple,
            )

        # 2. Category-specific name exclusion keywords
        cat_excl_pat = self._exclude_patterns.get(target_category)
        if cat_excl_pat and name and cat_excl_pat.search(name):
            return ClassificationDecision(
                accepted=False,
                target_category=target_category,
                primary_sme_category=None,
                is_primary=False,
                reason="excluded_category_keyword",
                primary_type=primary_type,
                types=types_tuple,
            )

        # 3. Resolve primary SME category
        primary_sme_cat = self.infer_primary_sme_category(primary_type, types_tuple)
        target_ptypes = self._primary_types.get(target_category, set())
        inc_pat = self._include_patterns.get(target_category)
        has_include_kw = bool(inc_pat and name and inc_pat.search(name))

        # Global exclusion keywords apply only when the place has no mapped SME primary category
        # and no positive tourism name signal (protects e.g. "Lion's Rest Hotel & Surf School").
        if (
            self._global_exclude_pattern
            and name
            and self._global_exclude_pattern.search(name)
            and primary_sme_cat is None
            and not has_include_kw
        ):
            return ClassificationDecision(
                accepted=False,
                target_category=target_category,
                primary_sme_category=primary_sme_cat,
                is_primary=False,
                reason="excluded_global_keyword",
                primary_type=primary_type,
                types=types_tuple,
            )

        # 4. Minimal mocks with neither primaryType nor types: allow unless excluded above
        if not primary_type and not types_tuple:
            return ClassificationDecision(
                accepted=True,
                target_category=target_category,
                primary_sme_category=target_category,
                is_primary=True,
                reason="no_type_metadata_passthrough",
                primary_type=primary_type,
                types=types_tuple,
            )

        # 5. Primary category match
        if primary_sme_cat == target_category:
            return ClassificationDecision(
                accepted=True,
                target_category=target_category,
                primary_sme_category=primary_sme_cat,
                is_primary=True,
                reason="primary_type_match",
                primary_type=primary_type,
                types=types_tuple,
            )

        # 6. Cross-category (secondary) match when primary category is another SME category
        secondary_triggers = self._secondary_triggers.get(target_category, set())
        has_secondary_trigger = bool(set(types_tuple) & secondary_triggers)

        if primary_sme_cat is not None and primary_sme_cat != target_category:
            allowed_targets = self._allowed_secondary_pairs.get(primary_sme_cat, set())
            if target_category not in allowed_targets:
                return ClassificationDecision(
                    accepted=False,
                    target_category=target_category,
                    primary_sme_category=primary_sme_cat,
                    is_primary=False,
                    reason="disallowed_secondary_overlap",
                    primary_type=primary_type,
                    types=types_tuple,
                )
            if has_secondary_trigger:
                return ClassificationDecision(
                    accepted=True,
                    target_category=target_category,
                    primary_sme_category=primary_sme_cat,
                    is_primary=False,
                    reason="allowed_secondary_type",
                    primary_type=primary_type,
                    types=types_tuple,
                )
            return ClassificationDecision(
                accepted=False,
                target_category=target_category,
                primary_sme_category=primary_sme_cat,
                is_primary=False,
                reason="missing_secondary_trigger",
                primary_type=primary_type,
                types=types_tuple,
            )

        # 7. Unmapped or generic primaryType (e.g. store, service, tourist_information_center)
        ambiguous_set = self._ambiguous_types.get(target_category, set())
        if not primary_type or primary_type in ambiguous_set:
            if has_include_kw or has_secondary_trigger:
                return ClassificationDecision(
                    accepted=True,
                    target_category=target_category,
                    primary_sme_category=target_category,
                    is_primary=True,
                    reason="ambiguous_rescued_by_signal",
                    primary_type=primary_type,
                    types=types_tuple,
                )
            return ClassificationDecision(
                accepted=False,
                target_category=target_category,
                primary_sme_category=None,
                is_primary=False,
                reason="ambiguous_without_tourism_signal",
                primary_type=primary_type,
                types=types_tuple,
            )

        # Specific unmapped primaryType (not in primary_types or ambiguous_primary_types):
        # keep only if both a secondary type trigger AND positive tourism keyword are present.
        if has_secondary_trigger and has_include_kw:
            return ClassificationDecision(
                accepted=True,
                target_category=target_category,
                primary_sme_category=None,
                is_primary=False,
                reason="unmapped_rescued_by_signal",
                primary_type=primary_type,
                types=types_tuple,
            )

        return ClassificationDecision(
            accepted=False,
            target_category=target_category,
            primary_sme_category=None,
            is_primary=False,
            reason="unmapped_non_tourism_primary_type",
            primary_type=primary_type,
            types=types_tuple,
        )

    def resolve_primary_flags(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Ensures each `Business_ID` in a collected DataFrame has at most one
        `Is_Primary_Category = True` row, respecting `category_priority` on ties.
        """
        if df.empty or "Business_ID" not in df.columns or "Is_Primary_Category" not in df.columns:
            return df

        priority_rank = {cat: idx for idx, cat in enumerate(self.category_priority)}
        out = df.copy()
        out["_cat_rank"] = out["Business_Category"].map(lambda c: priority_rank.get(c, 999))
        out["_is_prim_num"] = out["Is_Primary_Category"].astype(bool).astype(int)

        # Sort so highest priority primary candidate is first per Business_ID
        out = out.sort_values(
            by=["Business_ID", "_is_prim_num", "_cat_rank"],
            ascending=[True, False, True],
            kind="mergesort",
        )
        first_mask = ~out["Business_ID"].duplicated(keep="first")
        out["Is_Primary_Category"] = first_mask
        return out.drop(columns=["_cat_rank", "_is_prim_num"]).reset_index(drop=True)
