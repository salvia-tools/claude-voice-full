"""Codex の可視画面と入力欄を再現する。端末やＯＳには依存しない。"""
import codecs
import re
import unicodedata


def width(char):
    if unicodedata.combining(char) or unicodedata.category(char) in ('Mn', 'Me', 'Cf'):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1


def clipped(text, cols):
    result, used = '', 0
    for char in text:
        size = width(char)
        if used + size > cols:
            break
        result += char
        used += size
    return result


class Screen:
    def __init__(self, rows, cols):
        self.rows, self.cols = max(1, rows), max(1, cols)
        self.cells = [[' '] * self.cols for _ in range(self.rows)]
        self.y = self.x = 0
        self.top, self.bottom = 0, self.rows - 1
        self.saved = (0, 0)
        self.alternate = None
        self.wrap = False
        self.state = ''
        self.sequence = ''
        self.title = ''
        self.osc = None
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')

    @property
    def boundary(self):
        return not self.state and not self.decoder.getstate()[0]

    def lines(self):
        return [''.join(c for c in row if c is not None).rstrip() for row in self.cells]

    def resize(self, rows, cols):
        rows, cols = max(1, rows), max(1, cols)
        def resized(cells):
            result = [(row[:cols] + [' '] * cols)[:cols] for row in cells[:rows]]
            for row in result:
                if row[-1] is not None and width(row[-1][0]) == 2:
                    row[-1] = ' '
            return result + [[' '] * cols for _ in range(rows - len(result))]
        self.cells = resized(self.cells)
        if self.alternate is not None:
            cells, y, x, saved = self.alternate
            self.alternate = resized(cells), min(y, rows-1), min(x, cols-1), saved
        self.rows, self.cols = rows, cols
        self.y, self.x = min(self.y, rows-1), min(self.x, cols-1)
        self.top, self.bottom = 0, rows-1
        self.saved = min(self.saved[0], rows-1), min(self.saved[1], cols-1)
        self.wrap = False

    def erase(self, row, start, end):
        for x in range(max(0, start), min(self.cols, end)):
            if row[x] is None and x:
                row[x-1] = ' '
            elif row[x] and width(row[x][0]) == 2 and x+1 < self.cols:
                row[x+1] = ' '
            row[x] = ' '

    def scroll(self, count=1, reverse=False):
        for _ in range(min(count, self.bottom-self.top+1)):
            if reverse:
                self.cells.pop(self.bottom)
                self.cells.insert(self.top, [' '] * self.cols)
            else:
                self.cells.pop(self.top)
                self.cells.insert(self.bottom, [' '] * self.cols)

    def down(self):
        if self.y == self.bottom:
            self.scroll()
        else:
            self.y = min(self.rows-1, self.y+1)

    def put(self, char):
        size = width(char)
        if not size:
            x = self.x if self.wrap else self.x-1
            if x >= 0:
                if self.cells[self.y][x] is None:
                    x -= 1
                self.cells[self.y][x] += char
            return
        if self.wrap or self.x + size > self.cols:
            self.x = 0
            self.down()
            self.wrap = False
        if size > self.cols:
            return
        row = self.cells[self.y]
        self.erase(row, self.x, self.x+size)
        row[self.x] = char
        if size == 2:
            row[self.x+1] = None
        self.x += size
        if self.x >= self.cols:
            self.x = self.cols-1
            self.wrap = True

    def csi(self, sequence, final):
        if sequence == '?1049' and final in 'hl':
            if final == 'h' and self.alternate is None:
                self.alternate = self.cells, self.y, self.x, self.saved
                self.cells = [[' '] * self.cols for _ in range(self.rows)]
                self.y = self.x = 0
            elif final == 'l' and self.alternate is not None:
                self.cells, self.y, self.x, self.saved = self.alternate
                self.alternate = None
            self.wrap = False
            self.top, self.bottom = 0, self.rows-1
            return
        if not re.fullmatch(r'[\d;]*', sequence):
            return
        args = [int(v) if v else 0 for v in sequence.split(';')]
        n = args[0] or 1
        if final in 'Hf':
            self.y = min(self.rows-1, n-1)
            self.x = min(self.cols-1, (args[1] or 1)-1 if len(args)>1 else 0)
        elif final == 'A': self.y = max(0, self.y-n)
        elif final in 'Be': self.y = min(self.rows-1, self.y+n)
        elif final in 'Ca': self.x = min(self.cols-1, self.x+n)
        elif final == 'D': self.x = max(0, self.x-n)
        elif final == 'E': self.y, self.x = min(self.rows-1, self.y+n), 0
        elif final == 'F': self.y, self.x = max(0, self.y-n), 0
        elif final in 'G`': self.x = min(self.cols-1, n-1)
        elif final == 'd': self.y = min(self.rows-1, n-1)
        elif final == 'J':
            mode = args[0]
            for y, row in enumerate(self.cells):
                if mode == 2 or (mode == 0 and y > self.y) or (mode == 1 and y < self.y):
                    self.erase(row, 0, self.cols)
            if mode == 0: self.erase(self.cells[self.y], self.x, self.cols)
            if mode == 1: self.erase(self.cells[self.y], 0, self.x+1)
        elif final == 'K':
            self.erase(self.cells[self.y], self.x if args[0] == 0 else 0,
                       self.x+1 if args[0] == 1 else self.cols)
        elif final == 'X': self.erase(self.cells[self.y], self.x, self.x+n)
        elif final in 'P@':
            row = self.cells[self.y]
            n = min(n, self.cols-self.x)
            if row[self.x] is None:
                self.erase(row, self.x, self.x+1)
            if final == 'P':
                self.erase(row, self.x, self.x+n)
                row[self.x:] = row[self.x+n:] + [' '] * n
            else:
                row[self.x:] = ([' '] * n + row[self.x:])[:self.cols-self.x]
            if row[-1] is not None and width(row[-1][0]) == 2: row[-1] = ' '
        elif final in 'LM' and self.top <= self.y <= self.bottom:
            for _ in range(min(n, self.bottom-self.y+1)):
                if final == 'L':
                    self.cells.pop(self.bottom)
                    self.cells.insert(self.y, [' '] * self.cols)
                else:
                    self.cells.pop(self.y)
                    self.cells.insert(self.bottom, [' '] * self.cols)
        elif final in 'ST': self.scroll(n, final == 'T')
        elif final == 'r':
            top, bottom = n-1, (args[1] or self.rows)-1 if len(args)>1 else self.rows-1
            if 0 <= top < bottom < self.rows:
                self.top, self.bottom = top, bottom
                self.y = self.x = 0
        elif final == 's' and not sequence: self.saved = self.y, self.x
        elif final == 'u' and not sequence: self.y, self.x = self.saved
        else: return
        self.y, self.x = min(self.rows-1, self.y), min(self.cols-1, self.x)
        self.wrap = False

    def feed(self, data):
        for char in self.decoder.decode(data):
            if self.state in ('string', 'string_esc'):
                if char == '\x07' or (self.state == 'string_esc' and char == '\\'):
                    if self.osc is not None and self.osc.startswith(('0;', '2;')):
                        self.title = self.osc[2:]
                    self.osc = None
                    self.state = ''
                else:
                    if self.osc is not None and char != '\x1b':
                        self.osc = (self.osc + char)[-32768:]
                    self.state = 'string_esc' if char == '\x1b' else 'string'
                continue
            if self.state == 'csi':
                if '@' <= char <= '~':
                    self.csi(self.sequence, char)
                    self.sequence, self.state = '', ''
                elif char == '\x1b': self.state = 'esc'
                elif len(self.sequence) < 128: self.sequence += char
                continue
            if self.state == 'esc':
                self.state = ''
                if char == '[': self.state, self.sequence = 'csi', ''
                elif char in ']P_^':
                    self.state = 'string'
                    self.osc = '' if char == ']' else None
                elif char == '7': self.saved = self.y, self.x
                elif char == '8': self.y, self.x = self.saved; self.wrap = False
                elif char in 'DE':
                    self.down()
                    if char == 'E': self.x = 0
                    self.wrap = False
                elif char == 'M':
                    if self.y == self.top: self.scroll(reverse=True)
                    else: self.y = max(0, self.y-1)
                    self.wrap = False
                elif char == 'c': self.__init__(self.rows, self.cols)
                elif char in '()*+%#': self.state = 'charset'
                continue
            if self.state == 'charset': self.state = ''; continue
            if char == '\x1b': self.state = 'esc'
            elif char == '\r': self.x = 0; self.wrap = False
            elif char in '\n\x0b\x0c': self.down(); self.wrap = False
            elif char == '\b': self.x = max(0, self.x-1); self.wrap = False
            elif char == '\t': self.x = min(self.cols-1, (self.x//8+1)*8); self.wrap = False
            elif ord(char) >= 32 and char != '\x7f': self.put(char)


def region(lines):
    for i in range(len(lines)-1, -1, -1):
        if lines[i].startswith('›'):
            return lines[i:]
    return None


def compact(text):
    return ''.join(text.split())


def streaming_opening(lines):
    """生成中の最新の「• 本文」だけ。折り返しと段落の間の空行を区別する。"""
    area = region(lines)
    if not area or not any('esc to interrupt' in s.lower() for s in area[1:]):
        return None
    body = lines[:len(lines) - len(area)]
    if not body or not re.fullmatch('─{8,}', body[-1].strip()):
        return None
    # 過去の回答、入力欄、実行中のツールの出力を拾わない。
    for i in range(len(body) - 2, -1, -1):
        if body[i].startswith('• '):
            break
        if body[i].strip() and not body[i].startswith('  '):
            return None
    else:
        return None
    head = body[i][2:].strip()
    if not re.match(r'[ぁ-んァ-ヶ一-龯「『【]', head):
        return None
    gap = False
    for line in body[i+1:-1]:
        if not line.strip():
            gap = True
        elif gap:
            # 末尾の余白だけでは完成とみなさず、次の段落の出現を待つ。
            return head, True
        else:
            head += line.strip()
    return head, False


def confirmation(lines):
    text = compact(''.join(lines)).lower()
    return bool(re.search(r'enter(?:to)?(?:confirm|continue|submit|select|review|insert)', text) or
                re.search(r'esc(?:to)?(?:cancel|skip|close)', text))


def composer_empty(lines):
    area = region(lines)
    return bool(area and not re.match(r'›\s*\d+\.', area[0]) and
                any('? for shortcuts' in line for line in area[1:]) and not confirmation(area))


def composer_typing(lines):
    area = region(lines)
    return bool(area and compact(area[0][1:]) and
                not re.match(r'›\s*\d+\.', area[0]) and
                not composer_empty(lines) and not confirmation(area[1:]) and
                any('·' in line for line in area[1:]))


def composer_holds(lines, text):
    area = region(lines)
    sent = compact(text)
    if not area or not sent or re.match(r'›\s*\d+\.', area[0]):
        return False
    head = compact(area[0][1:])
    below = [line for line in area[1:] if compact(line) and compact(line) not in sent]
    if confirmation(below):
        return False
    return bool(head.startswith('[PastedContent') or
                (len(head) >= min(6, len(sent)) and head in sent))
