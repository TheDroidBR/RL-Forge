"""
RL Forge - Motores de Swap Especializados por Tipo de Item.
Cada motor opera de forma 100% isolada, garantindo que alterações
ou lógicas específicas de um item (ex: Boosts) jamais interfiram
no funcionamento de outros tipos (Rodas, Carros, Decalques, etc.).
"""

from .base import BaseSwapEngine
from .wheel_engine import WheelSwapEngine
from .body_engine import BodySwapEngine
from .decal_engine import DecalSwapEngine
from .goal_explosion_engine import GoalExplosionSwapEngine
from .boost_engine import BoostSwapEngine
from .antenna_engine import AntennaSwapEngine
from .topper_engine import TopperSwapEngine
from .banner_engine import PlayerBannerSwapEngine
from .trail_engine import TrailSwapEngine
from .engine_audio_engine import EngineAudioSwapEngine
from .avatar_border_engine import AvatarBorderSwapEngine
from .paint_finish_engine import PaintFinishSwapEngine
from .dispatcher import SwapEngineDispatcher

__all__ = [
    "BaseSwapEngine",
    "WheelSwapEngine",
    "BodySwapEngine",
    "DecalSwapEngine",
    "GoalExplosionSwapEngine",
    "BoostSwapEngine",
    "AntennaSwapEngine",
    "TopperSwapEngine",
    "PlayerBannerSwapEngine",
    "TrailSwapEngine",
    "EngineAudioSwapEngine",
    "AvatarBorderSwapEngine",
    "PaintFinishSwapEngine",
    "SwapEngineDispatcher",
]
