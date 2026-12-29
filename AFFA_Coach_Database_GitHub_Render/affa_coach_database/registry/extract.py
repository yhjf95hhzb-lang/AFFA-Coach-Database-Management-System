"""Reads coach details out of photos, PDF, Word and pasted text."""
import io, re, subprocess, zipfile
from datetime import datetime
from xml.etree import ElementTree

IMAGE_EXT = ('.jpg', '.jpeg', '.png', '.webp')
TEXT_EXT = IMAGE_EXT + ('.pdf', '.docx', '.txt')


def plain(text):
    """Lower case without Azerbaijani marks, so 'Atasının Adı' matches 'atasinin adi'."""
    text = str(text or '').replace('İ', 'i').replace('I', 'i').lower()
    text = text.translate(str.maketrans('əıüöşçğ', 'eiuoscg'))
    return ' '.join(re.sub(r'[^\w\s-]', ' ', text).replace('_', ' ').split())


ALIASES = {
    'first_name': ['ad', 'adi', 'first name', 'firstname', 'name', 'given name', 'имя'],
    'last_name': ['soyad', 'soyadi', 'last name', 'lastname', 'surname', 'family name', 'фамилия'],
    'full_name': ['ad soyad', 'adi soyadi', 'soyad ad', 's a a', 'full name', 'fio', 'фио', 'mesqci'],
    'father_name': ['atasinin adi', 'ata adi', 'atasi', 'father name', 'fathers name', 'patronymic', 'father_name', 'отчество'],
    'birth_date': ['dogum tarixi', 'doguldugu tarix', 'tevellud', 'anadan oldugu tarix', 'date of birth', 'birth date', 'birth_date', 'dob', 'дата рождения'],
    'fin_reference': ['fin', 'fin kod', 'fin kodu', 'fin code', 'personal no', 'pin', 'fin reference', 'fin_reference', 'фин'],
    'phone': ['telefon', 'telefon nomresi', 'mobil', 'mobil nomre', 'elaqe nomresi', 'tel', 'nomre', 'phone', 'phone number', 'whatsapp', 'телефон'],
    'email': ['e-poct', 'e poct', 'epoct', 'email', 'e-mail', 'e mail', 'mail', 'elektron poct', 'e-poct unvani', 'email address'],
    'region': ['region', 'rayon', 'seher', 'seher rayon', 'bolge', 'yasadigi yer', 'city'],
    'club': ['klub', 'club', 'teskilat', 'klub teskilat', 'is yeri', 'komanda'],
    'notes': ['qeyd', 'qeydler', 'notes', 'elave melumat'],
}
LOOKUP = {plain(alias): key for key, names in ALIASES.items() for alias in names}


def field_for(label, extra=()):
    """Which coach field a column title or a form label means."""
    for part in [label] + re.split(r'[/|(]', str(label or '')):
        key = plain(part)
        if key in LOOKUP:
            return LOOKUP[key]
        if key in extra:
            return 'custom:' + key
    return None


def ocr(data):
    from PIL import Image, ImageOps
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert('L')
    image.thumbnail((2200, 2200))
    if image.width < 1200:
        scale = 1200 / image.width
        image = image.resize((1200, int(image.height * scale)))
    png = io.BytesIO()
    ImageOps.autocontrast(image).save(png, 'PNG')
    run = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', _languages(), '--psm', '6'], input=png.getvalue(), capture_output=True, timeout=60, check=True)
    return run.stdout.decode('utf-8', 'replace')


def _languages():
    listed = subprocess.run(['tesseract', '--list-langs'], capture_output=True, timeout=20).stdout.decode()
    return '+'.join(x for x in ('aze', 'eng', 'rus') if x in listed.split()) or 'eng'


def docx_text(data):
    ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if archive.getinfo('word/document.xml').file_size > 5_000_000:
            raise ValueError('Word faylı çox böyükdür.')
        root = ElementTree.fromstring(archive.read('word/document.xml'))
    lines = []
    for row_or_paragraph in root.iter():
        if row_or_paragraph.tag == ns + 'tr':
            cells = [''.join(t.text or '' for t in c.iter(ns + 't')).strip() for c in row_or_paragraph.findall(ns + 'tc')]
            lines.append(' : '.join(x for x in cells if x))
    in_tables = {p for t in root.iter(ns + 'tbl') for p in t.iter(ns + 'p')}
    lines += [''.join(t.text or '' for t in p.iter(ns + 't')) for p in root.iter(ns + 'p') if p not in in_tables]
    return '\n'.join(lines)


def text_from(upload):
    """Text of an uploaded file, or ValueError with a message for the user."""
    name = upload.name.lower()
    if not name.endswith(TEXT_EXT):
        raise ValueError('Bu fayl növündən mətn oxunmur (şəkil, PDF, Word və ya TXT olmalıdır).')
    if upload.size > 10 * 1024 * 1024:
        raise ValueError('Fayl 10 MB-dan böyükdür.')
    upload.seek(0)
    data = upload.read()
    upload.seek(0)
    try:
        if name.endswith(IMAGE_EXT):
            text = ocr(data)
        elif name.endswith('.pdf'):
            from pypdf import PdfReader
            text = '\n'.join(page.extract_text() or '' for page in PdfReader(io.BytesIO(data)).pages[:5])
        elif name.endswith('.docx'):
            text = docx_text(data)
        else:
            text = data.decode('utf-8-sig', 'replace')
    except ValueError:
        raise
    except Exception as error:
        raise ValueError('Fayl oxunmadı.') from error
    if not text.strip():
        raise ValueError('Faylda oxuna bilən mətn tapılmadı. Skan edilmiş PDF-dirsə, şəkil kimi yükləyin.')
    return text[:20000]


def clean_date(value):
    match = re.search(r'\b(\d{1,2})[./\- ](\d{1,2})[./\- ](\d{4})\b', value)
    if match:
        value = '%s.%s.%s' % match.groups()
    for pattern in ('%d.%m.%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(value.strip()[:10], pattern).date().isoformat()
        except ValueError:
            pass
    return ''


def parse_text(text, extra_names=()):
    """Returns ({field: value}, [lines that were not used])."""
    extra = {plain(n): n for n in extra_names}
    lines = [' '.join(x.split()) for x in text.splitlines() if x.strip()]
    found, used = {}, set()

    def keep(key, value, *numbers):
        value = value.strip(' :;|-–—=.,')
        if key == 'birth_date':
            value = clean_date(value)
        if key and value and key not in found:
            found[key] = value
            used.update(numbers)

    for i, line in enumerate(lines):
        match = re.match(r'^(.{1,50}?)\s*(?::|=|\t| - | – )\s*(.*)$', line)
        if match and field_for(match[1], extra):
            key = field_for(match[1], extra)
            if match[2].strip():
                keep(key, match[2], i)
            elif i + 1 < len(lines) and not field_for(lines[i + 1], extra):
                keep(key, lines[i + 1], i, i + 1)
            continue
        key = field_for(line, extra)
        if key:  # label on one line, value on the next (identity cards)
            if i + 1 < len(lines) and not field_for(lines[i + 1], extra):
                keep(key, lines[i + 1], i, i + 1)
            continue
        words = line.split()
        for size in (4, 3, 2, 1):  # "Soyad Məmmədov" without a colon
            if len(words) > size and field_for(' '.join(words[:size]), extra):
                keep(field_for(' '.join(words[:size]), extra), ' '.join(words[size:]), i)
                break

    for i, line in enumerate(lines):
        mail = re.search(r'[\w.+-]+@[\w-]+\.[\w.-]+', line)
        if mail:
            keep('email', mail[0], i)
        phone = re.search(r'(?:\+?994|\b0)[\s\-()]*(?:10|12|50|51|55|60|70|77|99)[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}\b', line)
        if phone:
            keep('phone', phone[0], i)

    full = found.pop('full_name', '')
    if full:
        parts = full.split()
        if len(parts) >= 2:  # written as: Soyad Ad Ata
            found.setdefault('last_name', parts[0])
            found.setdefault('first_name', parts[1])
            if len(parts) > 2:
                found.setdefault('father_name', ' '.join(parts[2:]))
    for key in ('first_name', 'last_name', 'father_name'):
        if key in found:
            value = re.sub(r'\s+(oglu|oğlu|qizi|qızı)$', '', found[key], flags=re.I)
            if value.isupper():
                value = ' '.join(w[:1] + w[1:].replace('İ', 'i').replace('I', 'ı').lower() for w in value.split())
            found[key] = value[:100]
    for key in [k for k in found if k.startswith('custom:')]:
        found['custom:' + extra[key[7:]]] = found.pop(key)
    unused = [line for i, line in enumerate(lines) if i not in used]
    return found, unused
