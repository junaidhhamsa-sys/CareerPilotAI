"""Normalize ATS HTML while retaining visible section and list boundaries."""
import re
from html.parser import HTMLParser


class _PostingText(HTMLParser):
    _BLOCK = {'p', 'div', 'br', 'ul', 'ol', 'li', 'section', 'article', 'tr', *(f'h{i}' for i in range(1, 7))}
    _HIDDEN = {'script', 'style', 'template', 'noscript', 'iframe', 'svg'}

    def __init__(self):
        super().__init__()
        self.output = []
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in self._HIDDEN:
            self.hidden.append(tag)
        elif not self.hidden and tag in self._BLOCK:
            self.output.append('\n- ' if tag == 'li' else '\n')

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        elif not self.hidden and tag in self._BLOCK:
            self.output.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.output.append(re.sub(r'\s+', ' ', data))


def posting_text(description):
    text = str(description or '')
    if not re.search(r'<(?:/?[a-zA-Z][a-zA-Z0-9:-]*\b[^>]*|!--.*?)>', text, re.S):
        return text
    parser = _PostingText()
    parser.feed(text)
    parser.close()
    return '\n'.join(line.strip() for line in ''.join(parser.output).splitlines() if line.strip())
