class AdaptiveFilterManager:
    """
    V14 Quality-First Filter Manager (TimeToTrade + IQTrend Institutional Mode).
    Без деградації в DIAGNOSTIC (0.0) — бот завжди тримає високу планку якості сигналу.
    """

    LADDER = [
        {"level": 1, "adx": 18, "vol": 0.85, "fvg": 0.08, "label": "STRICT_PRO"},
        {"level": 2, "adx": 16, "vol": 0.72, "fvg": 0.06, "label": "NORMAL_PRO"},
        {"level": 3, "adx": 14, "vol": 0.65, "fvg": 0.05, "label": "BALANCED_PRO"},
    ]

    DRY_CYCLES_TO_FALLBACK = 36  # V16.1: 36 циклів по 25с = 15 хв (1 повна свічка M15 замість 5 хв!)
    SETUPS_TO_UPGRADE = 2

    def __init__(self):
        self.current_level = 0
        self.dry_streak = 0
        self.setup_streak = 0
        self.total_fallbacks = 0
        self.total_upgrades = 0
        self.level_history = []

    def get_filters(self) -> dict:
        return self.LADDER[self.current_level].copy()

    def report_cycle(self, setups_found: int, btc_regime: str = "UNKNOWN") -> dict:
        changed = False
        old_level = self.current_level

        # V16.1: У режимі CHOP або MANIPULATION забороняємо опускати планку нижче NORMAL_PRO
        if btc_regime in ("CHOP", "MANIPULATION", "VOLATILE") and self.current_level > 1:
            self.current_level = 1
            self.dry_streak = 0
            changed = True

        # Якщо на ринку сильний TREND і ми були на BALANCED_PRO — повертаємо в NORMAL_PRO
        if btc_regime == "TREND" and self.current_level == len(self.LADDER) - 1 and self.dry_streak >= 12:
            self.current_level = 1
            self.dry_streak = 0
            changed = True

        if setups_found == 0:
            self.dry_streak += 1
            self.setup_streak = 0
            max_allowed_level = 1 if btc_regime in ("CHOP", "MANIPULATION", "VOLATILE") else (len(self.LADDER) - 1)
            if self.dry_streak >= self.DRY_CYCLES_TO_FALLBACK and self.current_level < max_allowed_level:
                self.current_level += 1
                self.dry_streak = 0
                self.total_fallbacks += 1
                changed = True
        else:
            self.setup_streak += 1
            self.dry_streak = 0
            if self.setup_streak >= self.SETUPS_TO_UPGRADE and self.current_level > 0:
                self.current_level -= 1
                self.setup_streak = 0
                self.total_upgrades += 1
                changed = True

        result = {
            "changed": changed,
            "old_level": old_level,
            "new_level": self.current_level,
            "filters": self.get_filters(),
            "dry_streak": self.dry_streak,
            "setup_streak": self.setup_streak,
            "is_diagnostic": False,
        }

        if changed:
            direction = "⬇ FALLBACK" if self.current_level > old_level else "⬆ UPGRADE"
            self.level_history.append({
                "direction": direction,
                "from": self.LADDER[old_level]["label"],
                "to": self.LADDER[self.current_level]["label"],
            })
        return result

    def get_status(self) -> str:
        f = self.get_filters()
        return (
            f"[LEVEL {f['level']} {f['label']}] "
            f"ADX≥{f['adx']} VOL≥{f['vol']} FVG≥{f['fvg']} | "
            f"dry={self.dry_streak}/{self.DRY_CYCLES_TO_FALLBACK} "
            f"falls={self.total_fallbacks} ups={self.total_upgrades}"
        )
