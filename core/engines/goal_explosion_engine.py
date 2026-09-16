from pathlib import Path
from core.engines.base import BaseSwapEngine
from core.upk import patch_names
from core.i18n import t


class GoalExplosionSwapEngine(BaseSwapEngine):
    """
    Motor especializado em Explosões de Gol (Goal Explosions).
    Gerencia pacotes de explosão de gol contendo emissores de partículas,
    efeitos sonoros e meshes cinematográficos.
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))
        # 1. Substitui o nome do pacote raiz (ex: Explosion_Skull -> explosion_basic)
        data = patch_names(
            data,
            find=self.target_package,
            replace=self.orig_package,
            equipped_names=equipped_names
        )
        # 2. Substitui a entrada do pacote SeekFree caso exista (ex: Explosion_Skull_SF -> explosion_basic_SF)
        data = patch_names(
            data,
            find=f"{self.target_package}_SF",
            replace=f"{self.orig_package}_SF",
            equipped_names=equipped_names
        )
        # 3. Se o nome do item for diferente do pacote, substitui o nome específico (ex: Explosion_Skull -> Explosion_Basic_Green)
        if self.target_name != self.target_package or self.orig_name != self.orig_package:
            data = patch_names(
                data,
                find=self.target_name,
                replace=self.orig_name,
                equipped_names=equipped_names
            )
        return data

    def patch_colors(self, data: bytes) -> bytes:
        # Explosões de gol utilizam emissores pré-definidos
        return data
