"""Пагинация полного текста под лимит Telegram, без потери исходных значений."""


def units(value):
    return len(value.encode("utf-16-le")) // 2


def pages(value, limit=3800):
    result, current = [], ""
    for line in value.splitlines(keepends=True):
        if units(line) <= limit:
            if current and units(current + line) > limit:
                result.append(current)
                current = ""
            current += line
        else:
            # Одна пользовательская строка тоже может содержать много code points
            # в графеме. В этом редком случае показываем её целиком по частям.
            if current:
                result.append(current)
                current = ""
            for char in line:
                if units(current + char) > limit:
                    result.append(current)
                    current = ""
                current += char
    if current or not result:
        result.append(current)
    return result


def caption(value, limit=120):
    if units(value) <= limit:
        return value
    result = ""
    for char in value:
        if units(result + char) > limit - 1:
            break
        result += char
    return result + "…"
