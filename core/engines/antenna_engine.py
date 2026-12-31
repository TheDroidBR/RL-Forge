from core.engines.base import BaseSwapEngine
from core.upk import _get_name_indices, get_antenna_names_from_list, patch_names
from core.i18n import t


class AntennaSwapEngine(BaseSwapEngine):
    """
    Isolated swap engine for Antennas.
    Maps root package, _SF, item name, antenna-specific material (AT_*/Antenna_* MIC/MAT),
    mesh (*_SM), and thumbnail while leaving shared Antenna_Standard/Antenna_SK intact.
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        if self.target_package.endswith("_T") and self.orig_package.endswith("_T"):
            return super().patch_nametable(data, equipped_names)

        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))

        _, target_names = _get_name_indices(data)
        t_mat, t_mesh, t_thumb = get_antenna_names_from_list(target_names)
        e_mat, e_mesh, e_thumb = get_antenna_names_from_list(equipped_names)

        extras: list[tuple[str, str]] = []
        if t_mat and e_mat:
            self.log(f"[info] Antenna material mapping: {t_mat} -> {e_mat}")
            extras.append((t_mat, e_mat))
        if t_mesh and e_mesh:
            self.log(f"[info] Antenna mesh mapping: {t_mesh} -> {e_mesh}")
            extras.append((t_mesh, e_mesh))
        if t_thumb and e_thumb:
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
