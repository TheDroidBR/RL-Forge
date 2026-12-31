from core.engines.base import BaseSwapEngine
from core.upk import (
    patch_names,
    patch_upk_colors,
)
from core.i18n import t


class BoostSwapEngine(BaseSwapEngine):
    """
    Motor especializado em Aceleradores / Turbos (Rocket Boosts).
    Herda o pipeline criptográfico nativo lossless de BaseSwapEngine (1 ou múltiplos
    SeekFree Chunks, stride 36/24, fallback duplo de chave AES e preservação do
    bloco final em plaintext).
    Lida com o ecossistema complexo de turbos:
      1. Remapeamento seguro de nomes de pacote e item.
      2. Emissores de partículas e chamas de escape (Flame Burst / CarBoostGlowColor).
      3. Fumaça volumétrica (Inner_Color / Outer_Color).
      4. Tratamento de cor Preto Profundo com micro-epsilon (0.001) para manter
         as matrizes e octrees do motor de física UE3 finitas e 100% estáveis.
    Isolamento total: código de turbos NUNCA afeta rodas, carros ou decalques.
    """

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))
        data = patch_names(
            data,
            self.target_name,
            self.orig_name,
            equipped_names=equipped_names
        )
        if self.target_package.lower() != self.target_name.lower() or self.orig_package.lower() != self.orig_name.lower():
            data = patch_names(
                data,
                self.target_package,
                self.orig_package,
                equipped_names=equipped_names
            )
        return data

    def patch_colors(self, data: bytes) -> bytes:
        if self.rgb_color is None and self.rgb_color_flame is None:
            return data

        self.log(t("log_applying_rgb", "🎨 Applying boost particle & flame RGB paint..."))

        r, g, b = None, None, None
        if self.rgb_color is not None:
            cr, cg, cb = self.rgb_color
            if cr <= 0.02 and cg <= 0.02 and cb <= 0.02:
                cr, cg, cb = 0.001, 0.001, 0.001
            r = cr * self.rgb_intensity
            g = cg * self.rgb_intensity
            b = cb * self.rgb_intensity

        rf, gf, bf = None, None, None
        if self.rgb_color_flame is not None:
            f_r, f_g, f_b = self.rgb_color_flame
            if f_r <= 0.02 and f_g <= 0.02 and f_b <= 0.02:
                f_r, f_g, f_b = 0.001, 0.001, 0.001
            rf = f_r
            gf = f_g
            bf = f_b

        return patch_upk_colors(
            data,
            r=r, g=g, b=b, a=1.0 if r is not None else None,
            rf=rf, gf=gf, bf=bf, af=1.0 if rf is not None else None,
            item_name=self.target_name,
            is_boost=True
        )
