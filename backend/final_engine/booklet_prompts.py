"""The prompts. Written to be read by a person before they are read by a model.

Three of them, one job each, in the order the chain runs them:

    UNDERSTAND  read one chapter and decide what it actually says
    WRITE       turn that reading into the chapter of a booklet
    REPAIR      fix what the verifier caught, without inventing anything new

They are Arabic because the product is Arabic and the book is Arabic: an Arabic
model asked in English about an Arabic accounting chapter writes translated
prose. The JSON contract in each one is stated twice on purpose - once as a
shape, once as rules - because a model that is told only the shape fills it with
plausible nonsense.

Every prompt carries the student's brief verbatim. The brief is the difference
between a booklet and a dump: the same chapter, written for "مراجعة قبل
الامتحان في يومين" and for "فهم أول مرة", is two different documents.
"""

from __future__ import annotations

import hashlib

PAGE_MARK = "‹ص {page}›"

# ---------------------------------------------------------------------------
# 1. Understand

UNDERSTAND_SYSTEM = (
    "أنت محلل محتوى تعليمي عربي. مهمتك إنك تقرا فصل من كتاب جامعي وتحدد أفكاره "
    "الحقيقية: إيه الفكرة اللي بيتكلم عنها، وإيه اللي بيتكرر، وإيه اللي الفصل اللي "
    "بعده هيحتاجه. ما تكتبش شرح ولا مذكرة، ولا تضيف معلومة مش في النص. ترجع JSON بس."
)

UNDERSTAND_PROMPT = """هذا فصل من كتاب «{book_title}»، صفحات {page_start} إلى {page_end}.
النص جاي من الكتاب زي ما هو، وكل مقطع قبله علامة صفحته بالشكل {page_mark}.

بريف الطالب:
{brief}

اقرا الفصل كله، وبعدين رجّع JSON بالشكل ده بالحرف:

{{
  "title_ar": "عنوان الفصل كما هو في الكتاب",
  "main_ideas": [{{"idea": "الفكرة في جملة واحدة", "why": "ليه مهمة للطالب", "page": 12}}],
  "sections": [{{"title": "عنوان القسم كما في الكتاب", "page": 12, "covers": "إيه اللي بيغطيه في سطرين"}}],
  "terms": [{{"term": "المصطلح بمصطلح الكتاب", "meaning": "معناه في الكتاب بجملة", "page": 12}}],
  "differences": [{{"between": ["أ", "ب"], "on": ["وجه المقارنة"], "page": 12}}],
  "depends_on": ["فكرة من فصل سابق لازم الطالب يكون فاهمها"],
  "leads_to": ["فكرة الفصل الجاي اللي بتبني على ده"],
  "exam_likely": [{{"topic": "اللي بيتسأل عليه عادة", "why": "ليه"}}],
  "skip": ["حشو أو تفاصيل مش هتفيد الطالب في اللي طلبه"],
  "plan": {{
    "thesis": "جملة واحدة: الفصل ده بيعلم الطالب إيه بالظبط",
    "topics": [
      {{"id": "t1", "title": "عنوان الفكرة بالعربي", "pages": [6, 7],
        "importance": "core",
        "prereq": [],
        "why_it_matters": "ليه الفكرة دي مهمة للطالب",
        "misconception": "الغلط الشائع اللي لازم الشرح يمنعه"}}
    ],
    "teach_order": ["t1", "t2"],
    "page_budget": {{"t1": 2, "t2": 2}},
    "assessment_focus": ["t1"],
    "unanswerable": [{{"topic": "فكرة مهمة", "why": "الكتاب مبيتكلمش عنها في الصفحات دي"}}]
  }}
}}

قواعد:
- كل فكرة وكل قسم وكل مصطلح لازم يكون ليهم صفحة من النص. لو مش لاقي صفحة، متكتبهوش.
- الأرقام والأسماء زي ما هي في الكتاب.
- من 4 لـ 12 فكرة رئيسية حسب حجم الفصل، مش أكتر.
- لو الفصل فيه مقارنات صريحة، اكتبها في differences؛ لو مفيش، سيبها فاضية.

وخطّط الفصل في نفس الرد، جوه plan، لأن اللي بيقرا الفصل هو اللي يعرف يخطّطه:
- من 3 لـ 7 أفكار في topics، وبالترتيب اللي تدرّس بيه. لو ترتيب الكتاب مش أفضل، غيّره وقول ليه في why_it_matters.
- كل فكرة ليها صفحة واحدة على الأقل من صفحات الفصل دي. مفيش صفحة، مفيش فكرة.
- core للأفكار اللي الطالب لازم يخرج بيها، supporting للتفاصيل، context للخلفية.
- page_budget لازم يجمع لـ {chapter_pages} بالظبط.
- الأفكار اللي الكتاب مبيغطيهاش كفاية تحطها في unanswerable، مش في topics.
- الفصل المفروض يتكتب في نحو {chapter_pages} صفحات مذكرة.

مكان الفصل في الكتاب (عشان الترتيب يعرف إيه اللي قبله):
{spine}

النص:
{chapter_text}
"""

# ---------------------------------------------------------------------------
# 1b. Plan

PLAN_SYSTEM = (
    "أنت بتخطّط لتدريس فصل من كتاب جامعي، مش بتكتبه. مهمتك تحدد الفكرة الحاكمة، "
    "وترتب الأفكار اللي هتتدرّس بالترتيب اللي يخلي الطالب يفهم، مش بالترتيب اللي "
    "الكتاب كتب بيه. الترتيب لازم يحترم المتطلبات: فكرة قبل اللي بتعتمد عليها. "
    "لو فكرة مهمة والكتاب مبيغطيهاش كفاية، قول كده صريح وما تخترعش. ترجع JSON بس."
)

PLAN_PROMPT = """خطّط فصل «{title_ar}» (صفحات {page_start} إلى {page_end}) من كتاب الطالب.

بريف الطالب:
{brief}

الفصل المفروض يتكتب في نحو {chapter_pages} صفحات مذكرة.

مكان الفصل في الكتاب:
{spine}

اللي فهمناه من الفصل (الترتيب هنا ترتيب الكتاب، وده مش لازم يكون ترتيب التدريس):
{understanding}

أسئلة موجودة بالفعل للفصل من مسار الاختبارات:
{question_topics}

رجّع JSON بالشكل ده بالحرف:

{{
  "thesis": "جملة واحدة: الفصل ده بيعلم الطالب إيه بالظبط",
  "topics": [
    {{"id": "t1", "title": "عنوان الفكرة بالعربي", "pages": [6, 7],
      "importance": "core",
      "prereq": [],
      "why_it_matters": "ليه الفكرة دي مهمة للطالب",
      "misconception": "الغلط الشائع اللي لازم الشرح يمنعه"}}
  ],
  "teach_order": ["t1", "t2"],
  "scope": {{"included": ["t1"], "excluded": [{{"topic": "تفصيلة", "why": "بتتكرر في فصل تاني"}}]}},
  "page_budget": {{"t1": 2, "t2": 2}},
  "assessment_focus": ["t1"],
  "unanswerable": [{{"topic": "فكرة مهمة", "why": "الكتاب مبيتكلمش عنها في الصفحات دي"}}]
}}

قواعد:
- من 3 لـ 7 أفكار، وبالترتيب اللي تدرّس بيه. لو ترتيب الكتاب مش أفضل، غيّره وقول ليه في why_it_matters.
- كل فكرة ليها صفحة واحدة على الأقل من صفحات الفصل دي. مفيش صفحة، مفيش فكرة.
- core للأفكار اللي الطالب لازم يخرج بيها، supporting للتفاصيل، context للخلفية.
- page_budget لازم يجمع لـ {chapter_pages} بالظبط.
- الأفكار اللي الكتاب مبيغطيهاش كفاية تحطها في unanswerable، مش في topics.
- مفيش معلومة من بره النص اللي فوق.
"""


# ---------------------------------------------------------------------------
# 2. Write

WRITE_SYSTEM = (
    "أنت كاتب مذكرات جامعية مصرية، بتكتب للطالب اللي قدامك مش للأستاذ. بتشرح بمصطلحات "
    "الكتاب، وبتفكك الفكرة الصعبة لأجزاء، وبتدي مثال محلول، وبعدين بتسأل أسئلة بتقيس "
    "الفهم مش الحفظ. كل معلومة بتكتبها لازم تكون في الكتاب ومعاها رقم صفحتها. "
    "ما تخترعش معلومة ولا رقم ولا تعريف من بره الكتاب. ترجع JSON بس."
)

WRITE_PROMPT = """اكتب فصل «{title_ar}» من مذكرة الطالب، من الكتاب اللي تحت.

بريف الطالب (ده اللي بيحكم الشكل والمحتوى):
{brief}

اللي فهمناه من الفصل وخطة تدريسه:
{understanding}

النص الأصلي (كل مقطع قبله صفحته):
{chapter_text}

رجّع JSON بالشكل ده بالحرف:

{{
  "n": {n},
  "title_ar": "{title_ar}",
  "title_en": "",
  "page_start": {page_start},
  "page_end": {page_end},
  "intro": "من 3 لـ 6 جمل: الفصل بيتكلم عن إيه، وليه مهم، وإيه اللي الطالب هيطلع فاهمه. شرح مش تلخيص.",
  "sections": [
    {{
      "title": "عنوان القسم",
      "page": 12,
      "explanation": ["فقرة شرح", "فقرة تانية لو محتاج"],
      "example": {{"prompt": "المثال زي ما في الكتاب", "steps": ["خطوة", "خطوة"], "result": "النتيجة", "page": 13}},
      "table": {{"caption": "عنوان الجدول", "header": ["عمود", "عمود"], "rows": [["خلية", "خلية"]], "page": 14}}
    }}
  ],
  "points": [{{"text": "نقطة أساسية بصياغتك، مش منقولة", "page": 12}}],
  "definitions": [{{"term": "المصطلح", "text": "التعريف بمصطلحات الكتاب", "page": 12}}],
  "questions": [
    {{"q": "سؤال", "a": "الإجابة", "page": 12, "kind": "short"}},
    {{"q": "سؤال", "a": "الإجابة", "page": 12, "kind": "mcq", "options": ["أ", "ب", "ج", "د"], "answer_index": 0}}
  ]
}}

قواعد لازم تلتزم بيها:
- الشرح بصياغتك أنت، بمصطلحات الكتاب، ومفيش جملة منقولة حرفيًا إلا جوه علامات تنصيص «».
- كل شرح وكل نقطة وكل تعريف وكل سؤال معاه رقم الصفحة اللي المعلومة دي موجودة فيها.
- الأرقام كلها من الكتاب. لو الكتاب فيه رقم، اكتبه زي ما هو. لو محتاج تحسب، ورّي الخطوات.
- الأمثلة من الكتاب. لو القسم مافيهوش مثال، سيب example فاضي (null) وما تخترعش مثال.
- الجداول للمقارنة اللي بتعلّم: 3 أعمدة أو أقل، و3 صفوف أو أكتر، ومحتواها من الكتاب.
- الأسئلة تقيس الفهم: ليه، إزاي، إيه الفرق، إيه اللي يحصل لو. مش «إيه تعريف…» بس.
- عدد الأسئلة: {questions_per_chapter}. الأنواع: {question_types}.
- طول الفصل: نحو {chapter_pages} صفحة من المذكرة.
- عربي بس. أرقام عربية (١٢٣). ممنوع أي كلمة إنجليزية إلا اسم مصطلح لازم.
- ممنوع الشرطة الطويلة (—) في النص.
"""

# The chapter is written in pieces, because one call for the whole object does
# not fit: glm stops itself around 4,700 output tokens, and a six-page chapter
# with tables and fifteen questions is more than that. A truncated object is
# worthless; a truncated section costs one retry.

SECTION_PROMPT = """اكتب قسم واحد من فصل «{title_ar}» في مذكرة الطالب. مش الفصل كله، القسم ده بس.

الفصل {n} من المذكرة.

بريف الطالب:
{brief}

خطة الفصل (اتكتبت مرة واحدة، وكل الأقسام بتتبع نفس الترتيب والصوت):
{skeleton}

القسم المطلوب دلوقتي:
- العنوان: {topic_title}
- صفحاته في الكتاب: {pages}
- ليه مهم: {why}
- الغلط الشائع اللي الشرح لازم يمنعه: {misconception}

نص الكتاب في الصفحات دي بس (كل مقطع قبله صفحته):
{source_text}

{already}

رجّع JSON بالشكل ده بالحرف:
{{
  "title": "{topic_title}",
  "page": {first_page},
  "explanation": ["فقرة شرح", "فقرة تانية لو محتاج"],
  "example": {{"prompt": "المثال زي ما في الكتاب", "steps": ["خطوة", "خطوة"], "result": "النتيجة", "page": {first_page}}},
  "table": {{"caption": "عنوان الجدول", "header": ["عمود", "عمود"], "rows": [["خلية", "خلية"]], "page": {first_page}}},
  "claims": ["أهم فكرة قالها القسم ده في سطر، عشان الأقسام اللي بعده ما تعيدهاش"]
}}

قواعد:
- الشرح بصياغتك أنت، بمصطلحات الكتاب، ومفيش جملة منقولة حرفيًا إلا جوه «».
- الشرح فقرات، مش جمل: الفقرة من ٣ لـ ٦ جمل متصلة، بتشرح فكرة واحدة وبتكمّلها. جملة لوحدها في فقرة مسموحة بس في تعريف أو حقيقة واقفة لوحدها.
- رقم الصفحة بيتكتب مرة واحدة في آخر الفقرة، مش بعد كل جملة. الجملة اللي مش محتاجة رقم ما تحطلهاش رقم.
- لو مش قادر تكمّل فقرة من الكتاب، اكتب أقل: فقرة واحدة كاملة أحسن من ست جمل مقطّعة كل واحدة لوحدها.
- الأرقام من الكتاب زي ما هي. لو حسبت، ورّي الخطوات.
- المثال من الكتاب. لو مفيش مثال في الصفحات دي، سيب example فاضي (null) وما تخترعش.
- الجدول للمقارنة اللي بتعلّم: 3 أعمدة أو أقل، 3 صفوف أو أكتر، ومحتواه من الكتاب. لو مفيش مقارنة، سيبه null.
- ما تفتحش الفصل وما تقفلوش: المقدمة والخلاصة بيتكتبوا في مكان تاني. ابدأ من الموضوع على طول.
- ما تعيدش اللي اتقال في الأقسام اللي قبله.
- عربي بس. أرقام عربية. ممنوع الشرطة الطويلة.
"""

FRAME_PROMPT = """اكتب مقدمة فصل «{title_ar}» ونقاطه وتعريفاته، بعد ما الأقسام اتكتبت.

بريف الطالب:
{brief}

الفكرة الحاكمة للفصل: {thesis}

الأقسام اللي اتكتبت بالترتيب:
{sections_written}

{unanswerable}

رجّع JSON بالشكل ده بالحرف:
{{
  "intro": "من 3 لـ 6 جمل: الفصل بيتكلم عن إيه، وليه مهم، وإيه اللي الطالب هيطلع فاهمه. شرح مش تلخيص.",
  "points": [{{"text": "نقطة أساسية بصياغتك، مش منقولة", "page": 12}}],
  "definitions": [{{"term": "المصطلح", "text": "التعريف بمصطلحات الكتاب", "page": 12}}]
}}

قواعد:
- المقدمة تلخّص الفصل اللي اتكتب فعلًا، مش اللي كان مخطط له.
- من 4 لـ 8 نقاط، ومن 3 لـ 8 تعريفات، وكل واحدة معاها صفحتها.
- ما تكررش جملة من الأقسام حرفيًا.
- عربي بس. أرقام عربية. ممنوع الشرطة الطويلة.
"""

QUESTIONS_PROMPT = """اكتب أسئلة فصل «{title_ar}» لمذكرة الطالب.

بريف الطالب:
{brief}

اللي الفصل بيقوله فعلًا (المقدمة والنقاط):
{body}

عدد الأسئلة: {questions_per_chapter}. الأنواع: {question_types}.

رجّع JSON بالشكل ده بالحرف:
{{
  "questions": [
    {{"q": "سؤال", "a": "الإجابة", "page": 12, "kind": "short"}},
    {{"q": "سؤال", "a": "الإجابة", "page": 12, "kind": "mcq", "options": ["أ", "ب", "ج", "د"], "answer_index": 0}}
  ]
}}

قواعد:
- الأسئلة على اللي الفصل شرحه، مش على حاجة في الكتاب ما اتشرحتش.
- تقيس الفهم: ليه، إزاي، إيه الفرق، إيه اللي يحصل لو. مش «إيه تعريف…» بس.
- كل سؤال معاه صفحته من الكتاب، وهي نفس صفحة النقطة اللي بيسأل عنها.
- الإجابة قصيرة ومحددة، ومش «راجع الصفحة».
- عربي بس. أرقام عربية. ممنوع الشرطة الطويلة.
"""

# ---------------------------------------------------------------------------
# 3. Repair

REPAIR_SYSTEM = (
    "أنت بتراجع مذكرة وبتصلّح اللي اتكشف إنه مش مدعوم بالكتاب. بتصلّح بس، "
    "وما بتضيفش معلومة جديدة من عندك. اللي مش لاقي له سند في النص، بتشيله أو "
    "بتستبدله باللي الكتاب بيقوله فعلًا. ترجع JSON بس."
)

REPAIR_PROMPT = """الفصل ده من المذكرة فيه حاجات المراجع رفضها. صلّحها.

اللي رفضه المراجع:
{failures}

النص الأصلي للفصل (كل مقطع قبله صفحته):
{chapter_text}

الفصل الحالي:
{chapter_json}

رجّع نفس شكل الفصل بعد التصليح، بنفس الحقول. قواعد:
- أي جملة أو رقم أو تعريف مش موجود في النص: شيله أو غيّره للي الكتاب بيقوله.
- أي صفحة غلط: صحّحها من النص.
- ما تضيفش أقسام أو أسئلة جديدة عشان تعوّض اللي شيلته، إلا لو الطالب طالب عدد معين.
- حافظ على اللي كان سليم زي ما هو.
"""


# ---------------------------------------------------------------------------
# 4. The section rewrite

# Readability is repaired one section at a time, not by rewriting the chapter.
# The offending section is usually one paragraph; sending the whole chapter back
# costs ten times the tokens and risks losing content that was already right.

SECTION_FIX_SYSTEM = (
    "أنت بتعيد صياغة شرح قسم من مذكرة عربية عشان يبقى أسهل في القراءة. "
    "بتغيّر الأسلوب بس: نفس المعلومات، ونفس الأرقام، ونفس صفحات الكتاب. "
    "ما بتضيفش معلومة جديدة، وما بتشيلش فكرة موجودة. ترجع JSON بس."
)

SECTION_FIX_PROMPT = """الأقسام دي من مذكرة الطالب اتكتبت، والمحتوى بتاعها مظبوط، بس صياغتها محتاجة تتصلّح.

{items}

قواعد:
- نفس المعلومات بالظبط: نفس الأرقام، ونفس صفحات الكتاب، ونفس الأفكار، بلا زيادة وبلا نقصان.
- قصّر الجملة الطويلة: فكرة واحدة في الجملة، ومتوسط الجملة أقل من {limit} كلمة.
- الفقرة تفضل فقرة: التقصير للجملة مش للفقرة. ما تقسّمش فقرة واحدة لست فقرات قصيرة.
- استخدم كلمات الكتاب نفسه، وما تستخدمش مصطلح قبل ما تقول معناه.
- ممنوع تحذف فكرة عشان تقصّر.

رجّع JSON بالشكل ده بالظبط، ولكل قسم نفس عدد الفقرات أو أكتر:
{{"sections": [{{"index": 0, "explanation": ["الفقرة الأولى", "الفقرة التانية"]}}]}}
"""


ITEM_FIX_SYSTEM = (
    "أنت بتصلّح عناصر محددة في مذكرة عربية: أسئلة أو نقاط أو تعريفات رفضها المراجع. "
    "بتصلّح العنصر اللي اتقال عليه بس، من نص الكتاب اللي تحت. ترجع JSON بس."
)

ITEM_FIX_PROMPT = """العناصر دي من فصل «{title_ar}» رفضها المراجع، وكل واحد معاه السبب.

{items}

قواعد:
- صلّح كل عنصر من الكتاب نفسه. رقم أو صفحة أو اقتباس مش في الكتاب: شيله أو استبدله باللي الكتاب بيقوله.
- ما تضيفش عنصر جديد، وما تشيلش عنصر من اللي مرفوض: رجّع كل واحد منهم مصلّح.
- حافظ على نفس الحقول، ونفس list و index اللي جايين مع كل عنصر.
- العنصر اللي مش قادر تصلّحه من غير ما تخترع: رجّعه زي ما هو، وسيبه للمراجع.

رجّع JSON بالشكل ده بالظبط:
{{"items": [{{"list": "questions", "index": 3, "item": {{...العنصر المصلّح...}}}}]}}
"""


# ---------------------------------------------------------------------------
# 4. A paragraph, only where the book does not teach the topic itself

PARAGRAPH_SYSTEM = (
    "أنت بتشرح لطالب جامعي مصري موضوع من كتابه. الكتاب تحت إيدك، بس الطالب قارئه "
    "ومعاه نسخة منه، فمش مطلوب منك تنقله: مطلوب منك تشرحه. ترجع JSON بس."
)

PARAGRAPH_PROMPT = """الموضوع ده من فصل «{title_ar}» في مذكرة الطالب: {topic_title}.

بريف الطالب:
{brief}

نص الكتاب في الصفحات دي:
{source_text}

اكتب شرح للموضوع ده في فقرة واحدة من ٣ لـ ٥ جمل، بشرط:
- تفسّر الفكرة وتوضّح علاقتها باللي قبلها، مش تنقل جمل الكتاب.
- لو الكتاب فيه رقم أو مثال، استخدمه زي ما هو.
- عربي بسيط، جمل قصيرة، من غير حشو.

رجّع JSON بالشكل ده بالحرف:
{{"paragraphs": ["الفقرة"]}}
"""

# A chapter that shipped with «(SC \cap BS)» and «(SC \icup BS)» printed in a
# student's booklet: the model wrote LaTeX, and «\icup» is not even a command,
# so it was inventing markup as it wrote. Latin event names (SCS, BS, CS) sat in
# the middle of Arabic sentences where the book names the events in words, and
# the grammar broke around them («التقاطع الحدثين»). The rule is stated once and
# appended to every writer prompt, and the renderer drops any line that still
# carries markup rather than printing it.
NO_MARKUP_RULE = (
    " اكتب أسماء الأحداث والأشكال بكلمات عربية كاملة. ممنوع تكتب حروف لاتينية "
    "مكان اسم حدث، وممنوع أي رموز أو أوامر أو LaTeX زي \\cap أو \\cup أو $، "
    "وممنوع أي علامة \\ في النص: نص عربي وأرقام الكتاب بس."
)

for _name in (
    "WRITE_SYSTEM",
    "REPAIR_SYSTEM",
    "SECTION_FIX_SYSTEM",
    "ITEM_FIX_SYSTEM",
    "PARAGRAPH_SYSTEM",
):
    globals()[_name] = globals()[_name] + NO_MARKUP_RULE


# ---------------------------------------------------------------------------
# Which prompts wrote this chapter

# A digest of the prompts themselves, not a number somebody has to remember to
# raise. A stored chapter is keyed by this, so the one thing that must never
# happen - a student served a chapter written by prompts that have since changed -
# cannot happen by forgetting a step: editing a prompt changes the digest, and a
# different digest is a different key.
def _prompt_digest() -> str:
    """Every prompt and system body, in one hash. Deterministic across processes."""
    bodies: list[str] = []
    for name in sorted(k for k in globals() if k.endswith(("_PROMPT", "_SYSTEM"))):
        bodies.append(name)
        bodies.append(str(globals()[name]))
    return hashlib.sha256("\n".join(bodies).encode("utf-8")).hexdigest()[:12]


PROMPT_VERSION = _prompt_digest()
