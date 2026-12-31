from typing import Type
from core.engines.base import BaseSwapEngine
from core.engines.wheel_engine import WheelSwapEngine
from core.engines.body_engine import BodySwapEngine
from core.engines.decal_engine import DecalSwapEngine
from core.engines.goal_explosion_engine import GoalExplosionSwapEngine
from core.engines.boost_engine import BoostSwapEngine
from core.engines.antenna_engine import AntennaSwapEngine
from core.engines.topper_engine import TopperSwapEngine
from core.engines.banner_engine import PlayerBannerSwapEngine
from core.engines.trail_engine import TrailSwapEngine
from core.engines.engine_audio_engine import EngineAudioSwapEngine
from core.engines.avatar_border_engine import AvatarBorderSwapEngine
from core.engines.paint_finish_engine import PaintFinishSwapEngine


class SwapEngineDispatcher:
    """
    Roteador / Despachante inteligente de motores de swap.
    Garante que cada tipo de item seja processado exclusivamente
    pelo seu motor especializado (Strategy Pattern), mantendo
    isolamento absoluto entre todos os slots cosméticos.
    """

    ENGINES: dict[str, Type[BaseSwapEngine]] = {
        "wheels": WheelSwapEngine,
        "body": BodySwapEngine,
        "decal": DecalSwapEngine,
        "rocket boost": BoostSwapEngine,
        "boost": BoostSwapEngine,
        "goal explosion": GoalExplosionSwapEngine,
        "antenna": AntennaSwapEngine,
        "topper": TopperSwapEngine,
        "player banner": PlayerBannerSwapEngine,
        "trail": TrailSwapEngine,
        "engine audio": EngineAudioSwapEngine,
        "avatar border": AvatarBorderSwapEngine,
        "paint finish": PaintFinishSwapEngine,
        "__texture__": BaseSwapEngine,
    }

    @classmethod
    def get_engine_class(cls, slot: str | None, item_name: str = "") -> Type[BaseSwapEngine]:
        """Seleciona a classe do motor adequado com base no slot ou nomenclatura do item."""
        s = (slot or "").strip().lower()
        if s in cls.ENGINES:
            return cls.ENGINES[s]

        # Inferência por nome caso o slot venha vazio ou não padronizado
        name_lower = item_name.lower()
        if name_lower.startswith("wheel_"):
            return WheelSwapEngine
        if name_lower.startswith("body_"):
            return BodySwapEngine
        if name_lower.startswith("skin_") or "decal" in name_lower:
            return DecalSwapEngine
        if name_lower.startswith("boost_"):
            return BoostSwapEngine
        if "explosion" in name_lower:
            return GoalExplosionSwapEngine
        if name_lower.startswith("antenna_"):
            return AntennaSwapEngine
        if name_lower.startswith("hat_"):
            return TopperSwapEngine
        if name_lower.startswith("playerbanner_"):
            return PlayerBannerSwapEngine
        if name_lower.startswith("ss_"):
            return TrailSwapEngine
        if name_lower.startswith("engineaudio_"):
            return EngineAudioSwapEngine
        if name_lower.startswith("avatarborder_"):
            return AvatarBorderSwapEngine
        if name_lower.startswith("paintfinish_"):
            return PaintFinishSwapEngine

        return BaseSwapEngine

    @classmethod
    def create_engine(cls, slot: str | None, **kwargs) -> BaseSwapEngine:
        """Instancia o motor especializado correspondente."""
        item_name = kwargs.get("target_name") or kwargs.get("orig_name") or ""
        engine_cls = cls.get_engine_class(slot, item_name)
        return engine_cls(**kwargs)

    @classmethod
    def dispatch(cls, slot: str | None, **kwargs) -> dict:
        """Cria o motor e executa o swap de forma atômica e isolada."""
        engine = cls.create_engine(slot, **kwargs)
        return engine.execute()
