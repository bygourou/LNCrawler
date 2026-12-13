from html.parser import HTMLParser


class HTMLTextExtractor(HTMLParser):
    """Strip HTML tags from a synopsis string."""

    def __init__(self) -> None:
        super().__init__()
        self.text: list[str] = []

    def handle_data(self, data: str) -> None:
        self.text.append(data)

    def get_text(self) -> str:
        return " ".join(self.text)
