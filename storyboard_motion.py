"""Storyboard transition evidence and explicit ComfyUI context wiring."""
import re


def detected_continuation(raw, index, global_notes='', previous=None):
    """Accept a readable, explicit previous-shot link. Ordinary continuity is a cut."""
    if index < 2:
        return {'mode': 'none'}
    evidence = raw.get('incoming_continuation')
    quote = evidence.get('evidence') if isinstance(evidence, dict) and evidence.get('from_shot') == index - 1 else None
    result = explicit_continuation(quote, index)
    # Some models attach an outgoing instruction to the panel where it is printed.
    # Only recover this if the quotation names this exact next shot and says no cut.
    if result['mode']=='none' and evidence is None and previous:
        outgoing=previous.get('incoming_continuation')
        if isinstance(outgoing,dict) and outgoing.get('from_shot')==index:
            text=outgoing.get('evidence')
            if isinstance(text,str) and re.search(rf'\bcontinue\s+into\s+(?:sh(?:ot)?\s*)?0*{index}\b',text,re.I):
                result=explicit_continuation(text,index)
    if result['mode'] != 'none' or not isinstance(global_notes, str):
        return result
    # A board can put the cut rule in its global direction strip. Only use a
    # clause scoped to this exact adjacent pair and naming the preceding tail.
    pairs = list(re.finditer(r'\bSH0*(\d+)\s*[-–—→]\s*(?:SH)?0*(\d+)\s*:', global_notes, re.I))
    for i, pair in enumerate(pairs):
        if (int(pair[1]), int(pair[2])) != (index - 1, index):
            continue
        end = pairs[i + 1].start() if i + 1 < len(pairs) else len(global_notes)
        note = global_notes[pair.end():min(end, pair.end() + 240)]
        tail = motion_tail(note, index)
        if tail:
            return explicit_continuation(tail[0], index)
    return result


def motion_tail(text, index):
    return re.search(rf'\bmotion context\s+from\s+(?:sh(?:ot)?\s*)?0*{index - 1}\s+tail\b', text, re.I)


def explicit_continuation(quote, index):
    if not isinstance(quote, str) or len(quote) > 240:
        return {'mode': 'none'}
    no_cut = re.search(r'\b(?:no cut|without (?:a )?cut|no edit|single (?:continuous|unbroken) take)\b|无剪切|不切镜|一镜到底', quote, re.I)
    linked = re.search(r'\b(?:continu\w*|unbroken|from|into|same (?:camera|take))\b|接上|续接|连续', quote, re.I)
    hard_cut = re.search(r'\b(?:hard cut|match cut|cut to|jump cut|new angle)\b|硬切|切到|换机位', quote, re.I)
    explicit_tail = motion_tail(quote, index)
    target = re.search(r'\b(?:into|to)\s+(?:sh(?:ot)?\s*)?(\d+)\b', quote, re.I)
    if target and int(target[1]) != index:
        return {'mode': 'none'}
    if (explicit_tail or (no_cut and linked)) and not hard_cut:
        return {'mode': 'previous_shot', 'evidence': quote.strip()}
    return {'mode': 'none'}


def connect_previous_video(prompt, source_file, context_frames):
    """Wire the standard H3 encode/guider/video interfaces on a frozen branch."""
    def only(kind, matches=lambda _: True):
        ids = [key for key, node in prompt.items()
               if node['class_type'] == kind and matches(node.get('inputs', {}))]
        if len(ids) != 1:
            raise ValueError(f'Automatic continuation requires one compatible {kind} in the connected H3 workflow.')
        return ids[0]

    def add(kind, **inputs):
        key = str(max((int(k) for k in prompt if str(k).isdigit()), default=0) + 1)
        prompt[key] = {'class_type': kind, 'inputs': inputs}
        return key

    if any('MotionContext' in n['class_type'] for n in prompt.values()):
        raise ValueError('Use Independent or External Workflow for an existing Motion Context graph.')
    encode = only('ShotWorkspaceH3Encode')
    encoder = prompt[encode]['inputs']
    guide = only('BasicGuider', lambda inputs: inputs.get('conditioning') == [encode, 0])
    mux = prompt[only('CreateVideo')]['inputs']
    if 'vae' not in encoder or not all(k in mux for k in ('images', 'audio', 'fps')):
        raise ValueError('Automatic continuation needs the H3 video VAE and a wired audiovisual CreateVideo node.')
    loader = add('LoadVideo', file=source_file)
    video = add('GetVideoComponents', video=[loader, 0])
    context = add('MiniMaxH3MotionContext', conditioning=[encode, 0], latent=[encode, 1],
                  vae=encoder['vae'], context_length=str(context_frames), audio_context_length=0,
                  context_frames=[video, 0])
    prompt[guide]['inputs']['conditioning'] = [context, 0]
    trim = add('MiniMaxH3MotionContextTrim', images=mux['images'], audio=mux['audio'],
               fps=mux['fps'], trim_frames=[context, 1], match_tail=True)
    mux.update(images=[trim, 0], audio=[trim, 1])
    return loader
