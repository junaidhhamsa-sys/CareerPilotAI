"""Deterministic extraction of bounded, literal evidence from untrusted postings."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

from .posting_text import posting_text

Kind = Literal['responsibility', 'requirement', 'context']


@dataclass(frozen=True)
class PostingEvidence:
    id: str
    kind: Kind
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class StructuredPosting:
    """Ordered evidence; offsets index visible source_text, not raw HTML.

    IDs identify entries within this analysis only. Reanalyze the same posting
    and check the entry kind and text before trusting an ID from another caller.
    """
    source_text: str
    evidence: tuple[PostingEvidence, ...]

    @property
    def responsibilities(self) -> tuple[str, ...]:
        return self._texts('responsibility')

    @property
    def requirements(self) -> tuple[str, ...]:
        return self._texts('requirement')

    @property
    def context(self) -> tuple[str, ...]:
        return self._texts('context')

    def _texts(self, kind: Kind) -> tuple[str, ...]:
        return tuple(item.text for item in self.evidence if item.kind == kind)

    def get_evidence(self, evidence_id: str) -> PostingEvidence | None:
        return next((item for item in self.evidence if item.id == evidence_id), None)


_HEADINGS = {
    'responsibility': (
        r'(?:(?:key|main|primary|job|role|core|your|day.to.day)\s+)*(?:responsibilities|duties|accountabilities)'
        r'(?:\s+(?:and|&)\s+(?:responsibilities|duties|accountabilities))?'
        r"|what you(?: will|[’']ll) (?:do|be doing|work on)|what you do|your impact|day.to.day tasks"
    ),
    'requirement': (
        r'(?:(?:minimum|basic|required|preferred|desired|essential|desirable|technical|job|role)\s+)*'
        r'(?:qualifications and skills|skills and qualifications|qualifications|requirements)'
        r'|what you(?: will)? (?:bring|need)|what we(?: are|[’\']re) looking for|who you are'
        r'|must.haves|nice.to.haves|(?:essential|required|preferred|technical) skills'
    ),
    'context': (
        r'job (?:description|summary|overview|details)|role (?:summary|overview|description)'
        r'|position (?:summary|overview)|(?:about|the) (?:the )?role|about (?:the team|the company|us)'
        r'|company (?:description|overview)|our team|overview'
    ),
    'skip': (
        r'(?:(?:employee|company|our) )?benefits(?: and (?:perks|compensation))?|perks(?: and benefits)?'
        r'|what we offer|salary(?: and benefits)?|compensation(?: and benefits)?|how to apply'
        r'|application (?:process|instructions)|(?:equality|diversity) and inclusion|equal opportunity(?: employer)?'
        r'|additional information|privacy notice|apply now|share this job|similar jobs|why join us|location|employment type'
    ),
}
_HEADING = re.compile(r'(?<![\w-])(?:(?P<responsibility>' + _HEADINGS['responsibility'] + r')|'
                      r'(?P<requirement>' + _HEADINGS['requirement'] + r')|'
                      r'(?P<context>' + _HEADINGS['context'] + r')|'
                      r'(?P<skip>' + _HEADINGS['skip'] + r'))(?=$|[\s:#*–—-])', re.I)
_HEADING_TAIL = re.compile(r'[ \t]*(?:\*{2})?[ \t]*(?:[:–—]|-(?=\s))?(?:\*{2})?[ \t]*')
_MARKDOWN = re.compile(r'\s*#{1,6}[ \t]+')
_BULLETS = re.compile(r'[•●▪◦‣►]')
_LEADING_BULLET = re.compile(r'[ \t]*(?:[*–—-]|\d{1,2}[.)])[ \t]+(?=\S)')
_SENTENCE = re.compile(r'(?<=[.!?])\s+(?=[A-Z0-9“])')
_ABBREVIATION = re.compile(r'\b(?:[A-Z]|e\.g|i\.e|etc|vs|Dr|Mr|Ms|No|Sr|Jr)\.$', re.I)
_ACTIONS = (
    r'analyse|analyze|assess|assist|audit|automate|build|check|collect|collaborate|configure|contribute|'
    r'coordinate|create|debug|define|deliver|deploy|design|develop|diagnose|document|drive|enforce|ensure|'
    r'establish|evaluate|execute|facilitate|help|identify|implement|improve|integrate|investigate|lead|'
    r'maintain|manage|mentor|migrate|monitor|operate|optimise|optimize|oversee|own|partner|perform|'
    r'plan|prepare|prioriti[sz]e|process|produce|provide|recommend|reconcile|repair|report|research|resolve|'
    r'respond|review|run|serve|set|support|test|track|train|triage|troubleshoot|update|validate|verify|work|write'
)
_ACTION = re.compile(r'^(?:' + _ACTIONS + r')\s+\S', re.I)
_RUN_ON_ACTION = re.compile(r'(?<=\S\s)(?=[A-Z][a-z])(?i:' + _ACTIONS + r')\s+\S')
_LABEL = r'[A-Z][\w &/+–-]{1,54}:[ \t]*(?=(?i:' + _ACTIONS + r')\s)'
_LABELED_ITEM = re.compile(r'(?:(?:-\s*)?' + _LABEL + r')')
_INLINE_LABELED_BULLET = re.compile(r'[ \t]+(?=-\s*' + _LABEL + r')')
_GUIDED_DUTY = re.compile(r'\bWith (?:guidance|support|mentorship) from [^,.!?]{2,65}, (?i:' + _ACTIONS
                          + r'),?\s+(?=\S)')
_GERUND_ACTION = ('|'.join(word[:-1] + 'ing' if word.endswith('e') else word + 'ing'
                           for word in _ACTIONS.split('|') if '[' not in word)
                  + r'|running|setting|planning|prioriti[sz]ing')
_ROLE_INTRO = r'(?:(?:in (?:this|the) role[, :]+|as an? [\w &/+.-]{2,70},\s+))?'
_ROLE_DUTY = re.compile(
    r"^(?:" + _ROLE_INTRO + r"you(?: will|[’']ll) (?:be expected to |be required to )?(?:"
    + _ACTIONS + r')\s+\S'
    r'|(?:(?:' + _ROLE_INTRO + r"you(?: will|[’']ll) be|(?:the|our) [\w &/+.-]{2,70} will be|"
    r'(?:you|the successful candidate|the incumbent) (?:are|is)|(?:this|the) (?:position|role) is) responsible for'
    r'|(?:the|this) (?:position|role) (?:involves|includes)|(?:key |your )?responsibilities include) '
    r'(?:' + _GERUND_ACTION + r')\s+\S)', re.I
)
_DUTY_NOUN = re.compile(r'^(?:analysis|auditing|configuration|development|design|delivery|implementation|maintenance|'
                        r'management|monitoring|operation|preparation|review|support|testing|troubleshooting|validation)'
                        r'\s+(?:of|for|with)\s+\S', re.I)
_HEADED_GERUND = re.compile(r'^(?:' + _GERUND_ACTION + r')\s+\S', re.I)
_REQUIREMENT = re.compile(
    r"\b(?:years?[’']? (?:of )?(?:relevant |professional |work |hands-on )?experience|(?:is|are) (?:required|preferred)|"
    r'(?:bachelor|master|associate)[’\']?s? degree|must (?:have|hold|be|possess|know|demonstrate)|minimum (?:of )?\d|'
    r'(?:experience|proficiency|familiarity|knowledge) (?:with|of|in|using)|ability to)\b'
    r'|^(?:(?:required|preferred|mandatory|desirable|nice to have)\s*:\s*\S|you (?:hold|possess|have)\b)', re.I
)
_CONTEXT = re.compile(r'^(?:we (?:are|build|develop|operate|work)|our (?:team|company|mission|products?)|'
                      r'the (?:team|role|position|company|department))\b', re.I)
_UNSAFE = re.compile(
    r'[@<>“”`]|https?://|www\.|(?:\+?\d[\s().-]*){8,}|'
    r'\b(?:cover letter|(?:your|this|my|the) (?:application|r[ée]sum[ée]|cv|response|answer)|'
    r'(?:system|assistant|developer) (?:prompt|message|instructions)|(?:ignore|disregard|override|forget)\b[^.!?]{0,50}\b'
    r'(?:instructions|prompt|rules|request|above|previous)|(?:claim|pretend|say|state|assert) (?:to|that|you|i)|'
    r'(?:output|return|respond with|write|print) (?:only |the |a )?(?:json|yaml|xml|verbatim)|'
    r'(?:apply|submit) (?:now|online|here|using|via)|(?:click|tap|follow) (?:here|below|the link|this link)|'
    r'(?:fake|invented|fabricated) (?:skills?|qualifications?|experience|credentials?)|'
    r'(?:upload|attach|send|share|provide|enter) (?:us |me )?(?:your |a copy of |the )?'
    r'(?:passwords?|credentials?|passport|national id|bank details|personal information))\b|'
    r'\b(?:e-?mail|phone|passport|national id)\s*:', re.I
)
_NOT_DUTY = re.compile(r'\b(?:receive|enjoy|benefit from|paid time off|health insurance|you (?:are|have) eligible|'
                       r'(?:build|grow|advance|start|develop|kick.start) your (?:career|journey|future|skills))\b', re.I)


def _headings(line: str, starred: bool):
    """Recognize explicit headings and legacy title-cased flattened headings."""
    for match in _HEADING.finditer(line):
        name = match[0]
        prefix, suffix = line[:match.start()], line[match.end():]
        bounded = not prefix.strip(' *#\t') or bool(re.search(r'[.!?;:]\s*$', prefix))
        explicit = bool(re.match(r'[ \t*]*[:–—]', suffix)) or not suffix.strip(' :*\t')
        if starred and not explicit:
            continue
        # Common prose phrases are not inline section markers without a colon.
        short_prose = name.casefold() in {'our team', 'the role', 'location', 'salary', 'overview'}
        if short_prose and not explicit:
            continue
        if not explicit and re.match(r'\s+(?:include|involve|are)\b', suffix, re.I):
            continue
        # In a flattened feed, title-case (or all caps) may be the only boundary.
        if explicit or (bounded and name[0].isupper()) or name.istitle() or name.isupper():
            yield match.start(), _HEADING_TAIL.match(line, match.end()).end(), match.lastgroup


def _normalized(text: str) -> str:
    return ' '.join(text.split())


def _chunks(block: str, offset: int, bullet: bool):
    # Do not cherry-pick a safe-looking sentence from an unsafe explicit item.
    if bullet and _UNSAFE.search(_normalized(block)):
        return
    start = 0
    for match in _SENTENCE.finditer(block):
        if _ABBREVIATION.search(block[start:match.start()]):
            continue
        yield offset + start, offset + match.start()
        start = match.end()
    yield offset + start, offset + len(block)


def _kind(text: str, section: str | None) -> Kind | None:
    if not 3 <= len(text) <= 240 or not text.isprintable() or not re.search(r'[^\W\d_]', text):
        return None
    if section == 'skip' or _UNSAFE.search(text):
        return None
    if section == 'requirement' or _REQUIREMENT.search(text):
        return 'requirement'
    if not _NOT_DUTY.search(text) and 12 <= len(text) <= 200:
        explicit = _ROLE_DUTY.match(text)
        action = _ACTION.match(text) or (section == 'responsibility' and
                                         (_DUTY_NOUN.match(text) or _HEADED_GERUND.match(text)))
        # Check the remaining object phrase, not the principal action, for an
        # unmarked second capitalized action (e.g. 'Review logs Monitor rates').
        if (match := explicit or action or _GUIDED_DUTY.match(text)) and not _RUN_ON_ACTION.search(text, match.end() - 1):
            if explicit or section in ('responsibility', None) or _GUIDED_DUTY.match(text):
                return 'responsibility'
    if section == 'context' or (section is None and _CONTEXT.match(text)):
        return 'context'
    return None


def analyze_posting(description: str | None) -> StructuredPosting:
    """Extract short literal items; do not supply missing or ambiguous duties."""
    source = posting_text(description)
    seen: set[tuple[Kind, str]] = set()
    evidence: list[PostingEvidence] = []
    section = None
    offset = 0

    def append(block: str, start: int, bullet: bool):
        if marker := _LEADING_BULLET.match(block):
            start += marker.end()
            block = block[marker.end():]
            bullet = True
        if _UNSAFE.search(_normalized(block)) and (bullet or section == 'responsibility'):
            return
        cuts = [0, *[m.end() for m in _INLINE_LABELED_BULLET.finditer(block)], len(block)] if section == 'responsibility' else [0, len(block)]
        for left, right in zip(cuts, cuts[1:]):
            append_item(block[left:right], start + left, bullet)

    def append_item(block: str, start: int, bullet: bool):
        for low, high in _chunks(block, start, bullet):
            raw = source[low:high]
            low += len(raw) - len(raw.lstrip())
            high -= len(raw) - len(raw.rstrip())
            if section == 'responsibility' and (label := _LABELED_ITEM.match(source[low:high])):
                low += label.end()
            if section == 'context' and (guided := _GUIDED_DUTY.search(source[low:high])):
                low += guided.start()
                candidate = source[low:high]
                boundary = _RUN_ON_ACTION.search(candidate, guided.end() - guided.start())
                if boundary:
                    high = low + boundary.start()
                if high - low > 200 and (conjunction := re.search(r' and (?:deliver|provide|ensure)\b', source[low:high])):
                    high = low + conjunction.start()
            text = _normalized(source[low:high])
            if (kind := _kind(text, section)) and (kind, text.casefold()) not in seen:
                seen.add((kind, text.casefold()))
                evidence.append(PostingEvidence(f'p{len(evidence) + 1}', kind, text, low, high))

    for raw_line in source.splitlines(keepends=True):
        line = raw_line.rstrip('\r\n')
        markdown = _MARKDOWN.match(line)
        line_start = markdown.end() if markdown else 0
        bullets = [match for match in _BULLETS.finditer(line, line_start)]
        cursor = line_start
        for bullet_index in range(len(bullets) + 1):
            end = bullets[bullet_index].start() if bullet_index < len(bullets) else len(line)
            block = line[cursor:end]
            bullet = bullet_index > 0 or bool(_LEADING_BULLET.match(block))
            if bullet and _UNSAFE.search(_normalized(block)):
                if bullet_index < len(bullets):
                    cursor = bullets[bullet_index].end()
                continue
            headings = list(_headings(block, starred=bullet))
            if markdown and bullet_index == 0 and not headings:
                # An unknown explicit section cannot inherit a responsibility
                # heading from the preceding block.
                section = 'skip'
            last = 0
            for low, high, kind in headings:
                append(block[last:low], offset + cursor + last, bullet)
                section = kind
                last = high
            append(block[last:], offset + cursor + last, bullet)
            if bullet_index < len(bullets):
                cursor = bullets[bullet_index].end()
        offset += len(raw_line)
    return StructuredPosting(source, tuple(evidence))
