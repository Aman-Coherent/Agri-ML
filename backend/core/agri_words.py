"""
Is a text about farming at all?

Used for one check: a company whose pages never mention farming or food gets
no role from the (agricultural) role list. Without it, an AI that may only
choose from a fixed list stretches a role to fit - a shop-front maker became
an "Agri Equipment Manufacturer" in testing. A company that passes still has
its facts matched to the list by a question of its own (agri_analyzer.find_roles).

Words that also mean something else are left out or narrowed ("plant hire",
"nursery school", "news feed").
"""
from __future__ import annotations

import re

_STEMS = (
    # general
    r"agri\w*|agro\w*|farm(?:s|ers?|ing|land|yard)?|croplands?|crops?|cropping|harvest\w*|rural|krishi|kisan|mandi|"
    # inputs
    r"seeds?|seedlings?|saplings?|fertili[sz]\w*|bio-?fertili[sz]\w*|pesticid\w*|herbicid\w*|fungicid\w*|insecticid\w*|"
    r"weed ?killers?|bio-?stimulants?|compost\w*|manures?|mulch\w*|soils?|coco ?peat|peat|growing media|potting mix|"
    r"urea|npk|neem|micronutrients?|"
    # growing
    r"irrigat\w*|sprinklers?|drip|greenhouses?|glasshouses?|polyhouses?|poly ?tunnels?|shade ?nets?|hydropon\w*|aquapon\w*|"
    r"vertical farm\w*|microgreens?|horticult\w*|floricult\w*|garden\w*|landscap\w*|orchards?|vineyards?|plantations?|"
    r"(?:plant|tree|garden|wholesale|retail) nurser(?:y|ies)|nursery (?:plants?|stock)|(?:house|pot|potted|bedding|garden) ?plants|"
    r"turf|lawns?|grass|hay|straw|silage|fodder|tissue culture|"
    # machinery
    r"tractors?|combines?|harvesters?|plou?ghs?|tillers?|rotavators?|seed drills?|sprayers?|balers?|milking|"
    # animals
    r"livestock|cattle|cows?|calf|calves|bulls?|buffalo\w*|dairy|dairies|milk|sheep|lambs?|goats?|pigs?|swine|piggery|poultry|"
    r"chickens?|broilers?|layers? (?:hens?|farm)|hens?|turkeys?|eggs?|hatcher(?:y|ies)|veterinar\w*|vets?|animals?|equine|horses?|"
    r"(?:animal|cattle|cow|poultry|chicken|pig|fish|shrimp|aqua|horse|livestock|compound|dairy) feeds?|feed ?(?:mills?|additives?|"
    r"premix\w*|supplements?|stuffs?)|feeds (?:and|&)|silos?|barns?|bee ?keep\w*|apiar\w*|honey|meats?|beef|pork|abattoirs?|"
    # water
    r"fish\w*|shrimps?|prawns?|seafoods?|aqua\w*|salmon|trout|"
    # produce
    r"grains?|cereals?|wheat|rice|paddy|maize|corn|barley|oats|millets?|soy\w*|pulses|lentils?|potato\w*|onions?|vegetables?|"
    r"fruits?|fresh produce|cotton|jute|sugar ?cane|coffee|tea|cocoa|cacao|spices?|nuts|cashews?|almonds?|olives?|grapes?|"
    r"flowers?|bulbs|herbs?|mushrooms?|dates|bananas?|mango\w*|citrus|rubber plantations?|palm oil|oil ?seeds?|"
    r"organic|bio ?gas|forestry|agroforestry|foods?|foodstuffs?|beverages?|proteins?|"
    # common words in the languages most company sites use
    r"landwirt\w*|bauernh\w*|saatgut|d[uü]nger|futtermittel|tier(?:arzt|nahrung)\w*|g[aä]rtner\w*|"
    r"agric\w*|ferme|semences?|engrais|[eé]levage|b[eé]tail|jardin\w*|"
    r"semillas?|fertilizantes?|ganad\w*|riego|cultiv\w*|cosecha|invernaderos?|sementes?|adubos?|pecu[aá]ri\w*|"
    r"sementi|concimi|zootecni\w*|serre|vivai\w*|tohum\w*|g[uü]bre|tar[iı]m\w*|rolni\w*|nasion\w*|nawoz\w*|"
    r"landbouw|zaden|kwekerij\w*|pertanian|pupuk|benih|n[oô]ng nghi[eệ]p|ph[aâ]n b[oó]n"
)
_AGRI_RE = re.compile(rf"(?<![^\W_])(?:{_STEMS})(?![^\W_])", re.I)
_AGRI_CJK_RE = re.compile(r"农|農|种子|種子|肥料|化肥|饲料|飼料|畜|禽|养殖|養殖|渔|漁|温室|灌溉|果蔬|蔬菜|水产|水産|兽药|园艺|園芸|농업|비료|종자|사료|축산|食品|कृषि|खेती|किसान|बीज|เกษตร|ปุ๋ย|زراع|أسمدة|بذور|сельск|удобрен|семен|корм")


def mentions_farming(text: str) -> bool:
    return bool(_AGRI_RE.search(text) or _AGRI_CJK_RE.search(text))
