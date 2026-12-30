import json
from .models import StoredFile

DEFAULT_THEME = {'page_bg':'#f1f7f2','sidebar_bg':'#e8f3eb','accent':'#4f9465','text':'#23483b','card_bg':'#ffffff'}

def ui_theme(request):
    try:
        row = StoredFile.objects.filter(name='coachbase_ui_theme.json').first()
        if row:
            data = json.loads(bytes(row.content).decode('utf-8'))
            valid = all(isinstance(data.get(k), str) and len(data[k]) == 7 and data[k].startswith('#') for k in DEFAULT_THEME)
            if valid:
                return {'ui_theme': {**DEFAULT_THEME, **data}}
    except Exception:
        pass
    return {'ui_theme': DEFAULT_THEME}
