from core.engines.base import BaseSwapEngine
from core.upk import _get_name_indices, get_engine_audio_names_from_list, patch_names
from core.i18n import t


class EngineAudioSwapEngine(BaseSwapEngine):
    """
    Isolated swap engine for Engine Audio packages.
    Maps root package, _SF, item name, audio profile (*_Profile / *_AudioProfile),
    Wwise motor event (SFX_Motor_*), and car engine sound (Car_*_Engine).
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        if self.target_package.endswith("_T") and self.orig_package.endswith("_T"):
            return super().patch_nametable(data, equipped_names)

        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))

        _, target_names = _get_name_indices(data)
        t_prof, t_sfx, t_car = get_engine_audio_names_from_list(target_names)
        e_prof, e_sfx, e_car = get_engine_audio_names_from_list(equipped_names)

        extras: list[tuple[str, str]] = []
        if t_prof and e_prof:
            self.log(f"[info] Engine Audio profile mapping: {t_prof} -> {e_prof}")
            extras.append((t_prof, e_prof))
        if t_sfx and e_sfx:
            self.log(f"[info] Engine Audio SFX mapping: {t_sfx} -> {e_sfx}")
            extras.append((t_sfx, e_sfx))
        if t_car and e_car:
            extras.append((t_car, e_car))

        data = patch_names(
            data,
            self.target_package,
            self.orig_package,
            equipped_names=equipped_names,
            extra_mappings=extras or None,
        )
        if self.target_name.lower() != self.target_package.lower() or self.orig_name.lower() != self.orig_package.lower():
            data = patch_names(data, self.target_name, self.orig_name, equipped_names=equipped_names)
        return data

    def patch_colors(self, data: bytes) -> bytes:
        return data
