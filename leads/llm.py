"""One small entry point to the text model that the rest of the app already uses (OpenAI or Gemini, chosen in .env)."""
import json

from backend import services as s


class LLMError(Exception):
    pass


def ready():
    return s.ai_status()['text']['ready']


def model_info():
    st = s.ai_status()['text']
    return f"{st['provider']} {st['model']}"


def parse_json_object(raw):
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        start, end = str(raw).find('{'), str(raw).rfind('}')
        if start < 0 or end <= start:
            raise LLMError('The AI answer was not valid JSON.')
        try:
            data = json.loads(raw[start:end + 1])
        except ValueError:
            raise LLMError('The AI answer was not valid JSON.')
    if not isinstance(data, dict):
        raise LLMError('The AI answer was not a JSON object.')
    return data


def complete_json(instructions, payload, web_search=False):
    """Ask the configured text model for one JSON object. Raises LLMError with a readable message."""
    input_json = json.dumps(payload, ensure_ascii=False)
    try:
        if s.provider('text') == 'gemini':
            raw, _ = s.gemini_text(instructions, input_json, web_search, [])
        else:
            body = {'model': s.model_for('text', 'openai'), 'instructions': instructions, 'input': 'Answer with one JSON object. Request data (JSON):\n' + input_json}
            if web_search:
                body.update(tools=[{'type': 'web_search'}], tool_choice='required')
            else:
                body['text'] = {'format': {'type': 'json_object'}}
            res = s.ai('responses', body)
            raw = ''.join(x.get('text', '') for o in res.get('output', []) for x in o.get('content', []) if x.get('type') == 'output_text')
    except s.HTTPException as e:
        raise LLMError(str(e.detail)[:300])
    return parse_json_object(raw)


def search_json(instructions, payload):
    """Like complete_json with web search on. Returns (data, urls) where urls are the pages the search actually cited."""
    input_json = json.dumps(payload, ensure_ascii=False)
    try:
        if s.provider('text') == 'gemini':
            raw, urls = s.gemini_text(instructions, input_json, True, [])
        else:
            body = {'model': s.model_for('text', 'openai'), 'instructions': instructions, 'input': input_json,
                    'tools': [{'type': 'web_search'}], 'tool_choice': 'required'}
            try:        # ask for the full list of pages the search used, not only the ones quoted in the text
                res = s.ai('responses', dict(body, include=['web_search_call.action.sources']))
            except s.HTTPException:
                res = s.ai('responses', body)
            chunks = [x for o in res.get('output', []) for x in o.get('content', []) if x.get('type') == 'output_text']
            raw = ''.join(x.get('text', '') for x in chunks)
            urls = [a['url'] for x in chunks for a in x.get('annotations', []) or [] if a.get('type') == 'url_citation' and a.get('url')]
            for o in res.get('output', []):
                if o.get('type') == 'web_search_call':
                    act = o.get('action') or {}
                    urls += [src.get('url') for src in act.get('sources') or [] if isinstance(src, dict) and src.get('url')]
                    if act.get('url'):
                        urls.append(act['url'])
            urls = list(dict.fromkeys(urls))
    except s.HTTPException as e:
        raise LLMError(str(e.detail)[:300])
    return parse_json_object(raw), urls


def vision_json(instructions, images):
    """Send images (list of (mime, bytes)) to the vision capable text model. Returns a JSON object."""
    import base64
    try:
        if s.provider('text') == 'gemini':
            parts = [{'type': 'text', 'text': instructions + '\n\nReturn only the JSON object.'}] + \
                    [{'type': 'image', 'data': base64.b64encode(b).decode(), 'mime_type': m} for m, b in images]
            res = s.gemini_call({'model': s.model_for('text', 'gemini'), 'input': parts})
            blocks = [b for st in res.get('steps', []) if st.get('type', 'model_output') == 'model_output' and isinstance(st.get('content'), list)
                      for b in st['content'] if b.get('type') == 'text']
            raw = ''.join(b.get('text', '') for b in blocks) or str(res.get('output_text') or '')
        else:
            content = [{'type': 'input_text', 'text': 'Read the image(s) and answer with one JSON object.'}] + \
                      [{'type': 'input_image', 'image_url': f'data:{m};base64,' + base64.b64encode(b).decode()} for m, b in images]
            res = s.ai('responses', {'model': s.model_for('text', 'openai'), 'instructions': instructions,
                                      'input': [{'role': 'user', 'content': content}], 'text': {'format': {'type': 'json_object'}}})
            raw = ''.join(x.get('text', '') for o in res.get('output', []) for x in o.get('content', []) if x.get('type') == 'output_text')
    except s.HTTPException as e:
        raise LLMError(str(e.detail)[:300])
    return parse_json_object(raw)
