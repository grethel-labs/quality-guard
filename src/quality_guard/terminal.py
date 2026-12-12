"""Text from a repository, a tool or a server, made safe for a terminal."""


def printable(text: str) -> str:
    """Control characters become "?", so no text can move the cursor or hide a line."""
    return "".join(character if character.isprintable() else "?" for character in text)
