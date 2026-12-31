from core.engines.base import BaseSwapEngine
from core.upk import _get_name_indices, get_banner_names_from_list, patch_names
from core.i18n import t


class PlayerBannerSwapEngine(BaseSwapEngine):
    """
    Isolated swap engine for Player Banners.
    Maps root package (PlayerBanner_*), _SF, short banner asset (Banner_*),
    and thumbnail (Thumb_Banner_*).
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        if self.target_package.endswith("_T") and self.orig_package.endswith("_T"):
            return super().patch_nametable(data, equipped_names)

        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))

        _, target_names = _get_name_indices(data)
        t_short, t_thumb = get_banner_names_from_list(target_names)
        e_short, e_thumb = get_banner_names_from_list(equipped_names)

        extras: list[tuple[str, str]] = []
        if t_short and e_short:
            self.log(f"[info] Banner asset mapping: {t_short} -> {e_short}")
            extras.append((t_short, e_short))
        if t_thumb and e_thumb:
            self.log(f"[info] Banner thumb mapping: {t_thumb} -> {e_thumb}")
            extras.append((t_thumb, e_thumb))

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
