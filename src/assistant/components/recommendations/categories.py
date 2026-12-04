"""Name the four columns shared by acquisition and editorial selection."""

from typing import Literal


RecommendationCategory = Literal[
    "Understanding Daily", "Mainline Deep Read", "Frontier Radar", "Exceptional Event"
]

CATEGORIES: tuple[RecommendationCategory, ...] = (
    "Understanding Daily", "Mainline Deep Read", "Frontier Radar", "Exceptional Event"
)
