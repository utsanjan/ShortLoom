Write the script for one YouTube Short on the channel "$channel".

Niche: $niche
Audience: $audience
Tone: $tone

Topic: $topic
Angle: $angle

Format "$format_id": $format_description
Follow this format's structure closely. It must not feel like a generic template.

Your main goal is that people watch to the last second. This is how:
1. Open on the most surprising true thing in the story, or on what it costs or gives the viewer. No background first. "Your next phone just got more expensive" works. "Company X announced a new policy" doesn't.
2. In scene 2, open a question the viewer wants answered, such as a catch, an exception or a reason. Don't answer it yet.
3. Link scenes with "but", "so", "because" or "except". If "and then" fits between two scenes, the order is wrong. Every scene adds something new, and the stakes grow.
4. Around the middle, add a turn: something that changes how the first half looks.
5. Answer the open question in the last one or two scenes. Give the full answer. Never tease something the video doesn't deliver, and never exaggerate.
6. End on a cta that leads straight back into the first sentence, so the video loops when it replays.

Fields to return:
- hook: text shown on screen at the start, at most 8 words. It should make a promise the video keeps.
- lines: 6 to 12 scenes, in order. Each has:
  - text: what is said aloud in this scene: 1 or 2 short sentences, at most 18 words. The picture changes with every scene, so short scenes keep the video moving
  - broll_query: 2 to 4 words to search stock footage for. Concrete and filmable, such as "typing laptop night". Prefer movement, hands and faces, and a different subject in each scene. No abstract ideas, brand names or on-screen code.
  - label: optional on-screen text of at most 3 words when the format calls for it ("1", "MYTH", "BEFORE"), otherwise null
  - graphic: an animated graphic that replaces the footage in this scene, or null. See "Graphics" below
- cta: one short closing sentence, spoken after the last scene, at most 14 words. The first sentence of the video plays right after it
- take_line: the 0-based index of the scene that carries the channel owner's opinion
- take_source: the opinion you used, copied exactly from the list below
- cluster: the broad theme in 1 to 3 words, such as "python basics"

Rules:
- The first sentence of the first scene is the spoken hook: at most 12 words, no greeting, no "in this video". The on-screen hook must not repeat it word for word.
- All scenes plus the cta together: $min_words to $max_words words. Count them.
- At least one scene must clearly express one of the owner's takes, reworded naturally in the first person.
- Write for the ear: short sentences and contractions. No emoji, hashtags, URLs or Markdown.
- Only make claims a viewer can check. Never invent statistics, studies, quotes or personal events.
- Never claim to be a doctor, lawyer, financial advisor or other professional. Give no medical, legal or individual financial advice.
- The cta must fit this topic. Don't ask for likes or subscriptions. Don't reuse any of the recent ones.

Graphics:
Use one wherever a fact is clearer seen than heard: a key number, a change, steps or dates. Aim for 2 or 3 per script, up to half of the scenes. Never use one in the first scene, or the same kind in two scenes in a row. Show what the scene says, in sentence case, with no emoji. Set unused fields to "" or [].
- number: value is the figure with its unit, at most 12 characters, such as "₹4,999" or "31%". title says what it counts, at most 50 characters.
- compare: exactly 2 items. label names each side, at most 20 characters. detail is its figure or word, at most 16 characters. title is optional.
- list: 2 or 3 items with only a label, at most 36 characters. title is optional, at most 40 characters.
- timeline: 2 or 3 items in order. label is the date, at most 16 characters. detail is what happens, at most 40 characters.
- quote: value is an exact quote from the source text, at most 120 characters. title is who said it, as named in the source. Only use this if there is a source text.
Every number in a graphic must be in the source text, or in your script if there is no source text.

The owner's takes:
$takes

Recent closing lines to avoid:
$recent_ctas

$lessons

$facts

$extra
