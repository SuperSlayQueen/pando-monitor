"""Standard Telegram topic icons, available without a Premium subscription."""

from app.classifier.models import Category


TOPIC_ICON_IDS: dict[Category, str] = {
    Category.GRAPHIC_DESIGN: "5310039132297242441",  # palette
    Category.INFOGRAPHIC: "5350305691942788490",  # chart
    Category.BRANDING: "5309958691854754293",  # diamond
    Category.PRESENTATION: "5373251851074415873",  # paper and pencil
    Category.AI: "5309832892262654231",  # robot
}
