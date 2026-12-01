import re


NOTE_SECTION = re.compile(r'^(?:(\d+)\s*[.．]\s*)?(연결\s*|별도\s*)?재무제표\s*(?:에\s*대한\s*)?주석$')
NEXT_SECTION = re.compile(
    r'^(?:(\d+)\s*[.．]\s*(?:(?:별도\s*)?재무제표|배당에\s*관한\s*사항|증권의\s*발행[^\t]*|'
    r'기타\s*재무에\s*관한\s*사항|재무제표\s*재작성[^\t]*)|[IVXⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\s*[.．]\s*'
    r'(?:이사의\s*경영진단|회계감사인|이사회\s*등|주주에\s*관한)[^\t]*)$'
)
NOTE_TITLE = re.compile(r'^(\d{1,3})(?:\s*[-–]\s*(\d{1,3}))?(?:[.．]\s*|\s+)(?=[가-힣A-Za-z])[^\t/]{1,95}$')


def topics(lines, chapter):
    entries = []
    title = '주석 개요'
    content = []
    previous = (0, 0)
    chapter_numbering = False
    for line in lines:
        match = NOTE_TITLE.fullmatch(line)
        if match:
            number, sub = int(match[1]), int(match[2] or 0)
            if previous == (0, 0) and number == chapter and number != 1 and sub == 1:
                chapter_numbering = True
            if chapter_numbering:
                sequence = (sub, 0) if number == chapter else (0, 0)
            else:
                sequence = (number, sub)
            new_topic = sequence[0] == previous[0] + 1 or (
                sequence[0] == previous[0] and sequence[1] == previous[1] + 1
            )
            if new_topic:
                if content:
                    entries.append({'title': title, 'lines': content})
                title, content, previous = line, [], sequence
                continue
        if line.strip(' /\t'):
            content.append(line)
    if content:
        entries.append({'title': title, 'lines': content})
    return entries


def extract_notes(text):
    lines = text.splitlines()
    sections = {}
    start = None
    section = None
    for index in range(len(lines) + 1):
        line = lines[index] if index < len(lines) else ''
        match = NOTE_SECTION.fullmatch(line)
        boundary = NEXT_SECTION.fullmatch(line) if start is not None else None
        if boundary and boundary[1] and section[1] and int(boundary[1]) <= section[1]:
            boundary = None
        if start is not None and (match or boundary or index == len(lines)):
            basis, chapter = section
            entries = topics(lines[start:index], chapter)
            size = sum(len(item['lines']) for item in entries)
            if size and (basis not in sections or size > sections[basis][0]):
                sections[basis] = (size, entries)
            start = None
        if match:
            start = index + 1
            section = ('연결' if (match[2] or '').strip() == '연결' else '별도', int(match[1] or 0))
    return {basis: entries for basis, (_size, entries) in sections.items()}
