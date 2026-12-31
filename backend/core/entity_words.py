"""
Which entities of the role list can fit a company at all?

The list has 240 roles. Small AI models only skim a list that long and pick a
neighbour of the right role (a nursery became a "Seed Company"). So the code
first narrows it down: an entity is offered when one of its words is in the
company's facts. The words are deliberately broad - they only decide what the
AI gets to judge, never what the company is.

An entity without words here (e.g. added to the CSV later) is always offered.
"""
from __future__ import annotations

import re

from backend.core.taxonomy import Role, get_taxonomy

_GREENHOUSE = r"green ?house|poly ?house|glass ?house|net ?house|shade ?net|hydropon|controlled[ -]environment|\bcea\b|vertical farm|indoor farm"
_MAKES = r"manufactur|\bmake|\bmaking|produc|fabricat|formulat|factory"
_TRADES = r"distribut|wholesal|suppl|import|trad(?:e|ing)|dealer|stockist|\bsell|retail|shop|store"

_WORDS = {
    "Seeds & biologicals": r"\bseed|hybrid|germplasm|variet|bio-?fertili|bio-?pestic|biological|inocula|microb|breed",
    "Fertilizers": r"fertili|nutrient|\bnpk|urea|manure|compost|humic|humate|potas|phosph|sulphate|sulfate|soil condition|soil improve|agricultural lime|gypsum|dolomit|guano",
    "Crop protection": r"pesticid|herbicid|fungicid|insecticid|agro-? ?chem|crop protect|crop care|weed ?killer|growth regulator|fumig|rodenticid|plant protect",
    "Coco peat / substrate": r"\bcoco|\bcoir|\bpeat|substrate|growing medi|potting|perlite|vermiculite|soil mix|mulch",
    "Agri inputs & solutions": r"agri|agro|farm|crop|fertili|pesticid|\bseed|agronom",
    "Innovative agri solutions": r"innovat|novel|\bnano|smart|precision|biotech|patent",
    "Livestock nutrition & vet": r"veterin|animal|vaccin|\bfeed|premix|additive|supplement|livestock|poultry med|deworm|equine|horse",
    "Aquaculture input & tech": r"aqua|fish|shrimp|prawn|\bpond",
    "GH/CEA consortium": _GREENHOUSE,
    "GH sustainability consulting": _GREENHOUSE,
    "GH construction & hydroponics": _GREENHOUSE,
    "Vertical racking": r"\brack|vertical farm|shelving",
    "Liquid storage": r"\btank|\bsilo|water stor|liquid stor|cistern|slurry|rainwater",
    "Plastics": r"plastic|\bfilm|\bpipe|\bpvc|hdpe|polythene|polyethylene|mulch|tarpaulin|\bnets?\b|netting|geomembrane|liner|weed (?:mat|control)|ground cover|\btrays?\b|crate|woven|twine",
    "Farm machinery": r"tractor|harvest|machin|implement|plou?gh|\btill|rotavat|cultivator|spray|\bbale|thresh|seeder|planter|mower|farm equip|spare part|chain ?saw|brush ?cutter|trailer|loader|garden tool|agricultural (?:tool|equip)",
    "Irrigation": r"irrigat|\bdrip|sprinkler|\bpump|\bvalve|fertigat|\bhose|bore ?well|watering",
    "Tech / digital": r"software|\bapps?\b|platform|\bsaas|digital|market ?place|e-?commerce|traceab|information system",
    "Agri-tech, IoT, drones, robotics": r"drone|\biot\b|sensor|robot|automation|\bgps|satellite|precision",
    "Strategy & CEA advisory": r"consult|advis|strateg|feasib",
    "Market intelligence": r"market (?:research|data|intel|report|analy)|\bprices?\b|intelligence|analytics|statistic",
    "Sustainability platform": r"carbon|\besg\b|impact|climate",
    "Sustainable & regenerative": r"organic|regenerat|natural farm|vermi|compost|bio-?(?:fert|pest|stim|input)",
    "Agri input / equipment manufacturer": _MAKES,
    "Agri input / equipment distributor": _TRADES,
    "Regional trading": r"trad(?:e|ing)|mandi|commission agent|commodit|outlet|\bshop|\bstore\b|wholesal|rural",
    "Dealers, distributors & importers": r"dealer|stockist|wholesal|import|distribut|authori[sz]ed",
    "Exporters & trading": r"export|import|trad(?:e|ing)",
    "Supply chain & logistics": r"cold (?:stor|chain|room)|warehous|logistic|transport|freight|customs|procure|aggregat|sourcing|sources|storage|shipping|haulage",
    "Large-scale farm / agribusiness": r"\bfarm|estate|plantation|agribusiness|\bgrow|cultivat|orchard|vineyard|winery|\bwine|\bproduce\b|harvest|fruit|vegetable|coffee|\btea\b|grain|\brice\b",
    "GH/CEA operators": _GREENHOUSE,
    "Urban / vertical": r"vertical farm|urban farm|microgreen|rooftop|indoor farm",
    "Nurseries & landscaping": r"nurser|\bplants?\b|flower|garden|landscap|\btrees?\b|tissue culture|sapling|propagat|\blawn|floric|florist|perennial|rootstock|\bturf|shrub|horticult|\bbulbs?\b|graft",
    "Organic / regenerative": r"organic|natural farm|regenerat|(?:chemical|pesticide)-free",
    "Renewable energy adopters": r"solar|agrivolt|bio-?gas|bio-?cng|biomass|anaerobic",
    "Alt protein & circular": r"plant-based|vegan|vegetarian|insect protein|\bprotein|by-?product|agri\w* waste|crop residue|co-?pack|private[ -]label|contract (?:pack|manuf)|food[ -]tech|upcycl|meat (?:alternative|substitute)",
    "Crop farming": r"\bgrow|\bfarm|cultivat|\bcrops?\b|cooperative|producer organi|fruit|vegetable|grain|\brice\b|wheat|maize|coffee|\btea\b|spice|grape|vineyard|\bwine|\bproduce\b|\bnuts?\b|potato|onion|cotton|mango|banana|citrus|tomato|garlic|pulses|olive|cocoa",
    "Livestock farms": r"dairy|\bmilk|cattle|\bcows?\b|sheep|\bgoat|buffalo|livestock|\bmeat|\bbeef|\blamb|\bpigs?\b|pork|\bghee|cheese|butter|yogh?urt|\bcurd",
    "Poultry": r"poultry|chicken|\beggs?\b|broiler|hatcher|\bchicks?\b|turkey|\bduck",
    "Vet hospitals": r"veterin|\bvets?\b|animal (?:hospital|clinic)",
    "Feed mill": r"\bfeeds?\b|fodder|silage|\bhay\b|feedstuff|feeding",
    "Fish & shrimp farms": r"\bfish|shrimp|prawn|seafood|salmon|trout|\bcrab|shellfish|oyster|lobster|squid",
    "Aquaponics & RAS": r"aquaponic|recirculating|\bras\b",
    "Aqua products & services": r"aqua(?!rell)|fish (?:farm|feed)|fishing|shrimp|\bpond",
    "Agri & food security authorities": r"ministry|government|authority|agency|federal",
    "Regional development authorities": r"department|district|government|council|authority",
    "Water & irrigation authorities": r"water (?:board|authority|district)|irrigation (?:department|authority|district)|canal|government",
    "Investors & VCs": r"invest|venture|private equity|incubat|accelerator",
    "Banks & DFIs": r"\bbank|\bloan|\bcredit|financ|lending",
    "Certification & labs": r"certif(?:y|ies|ication (?:body|service))|laborator|\blab\b|testing|inspection|standards (?:org|body)|field trial|analysis",
}
_RES = {entity: re.compile(words, re.I) for entity, words in _WORDS.items()}

# What the facts must mention before a role with such a name is even offered.
# These stop the mistakes AIs keep making: every maker of food powder became
# an "Agri-input Manufacturer", every wholesaler an exporter.
_INPUTS = (
    r"\bseeds?\b|seedling|fertili|pesticid|herbicid|fungicid|insecticid|agro-? ?chem|crop (?:protect|care|medicine)|"
    r"growth (?:regulator|promoter)|bio-?(?:stimul|logical|input)|compost|manure|\bfeeds?\b|premix|veterin|agri\w*[ -]inputs?|coco|substrate"
)
_EQUIPMENT = (
    r"equipment|machin|tractor|implement|spray|\bpump|irrigat|instrument|\bcages?\b|\bsilo|\btools?\b|\btank|"
    r"green ?house|harvest|\bnets?\b|plough|tiller|cultivator|system"
)
_NEEDS = [
    (r"^Agri-input|\bAgri-input\b", _INPUTS),
    (r"^Agri (?:Equipment|Brand|Contract)\b", f"{_INPUTS}|{_EQUIPMENT}"),
    (r"Export", r"export|international|worldwide|overseas|abroad|global|countries"),
    (r"Import", r"import"),
    (r"Rental|Hiring", r"\brent|\bhir(?:e|ing)\b|leas(?:e|ing)"),
    (r"Advis|Consultant", r"consult|advis|agronom|training"),
    (r"^(?:Veterinary|Animal Health|Mobile Vet)", r"veterin|\bvets?\b|medic|vaccin|animal health|pharma"),
    (r"Organic", r"organic|natural|regenerat|\bbio"),
    (r"Pipe", r"\bpip(?:e|ing)|tub(?:e|ing)|hose|fitting|irrigat|\bdrip"),
    (r"Mulch Film", r"mulch|greenhouse|polytunnel|poly ?house|silage|(?:agri|farm|crop)\w*[ -](?:film|plastic)"),
    (r"Cold Storage", r"cold|frozen|freez|chill|refrigerat"),
    (r"Transport|Freight", r"transport|logistic|freight|customs|shipping|haulage"),
    (r"Contract\b|Toll\b|Private-label|Co-packer", r"contract|toll|private[ -]label|co-?pack|third[ -]party|for (?:other|brands)|\boem\b|job work|custom"),
]
_NEEDS_RES = [(re.compile(role), re.compile(words, re.I)) for role, words in _NEEDS]


def _allowed(role: Role, facts: str) -> bool:
    needs = [words for name, words in _NEEDS_RES if name.search(role.name)]
    if "Export" in role.name and "Import" in role.name:  # "Importer / Exporter": one of them is enough
        return any(words.search(facts) for words in needs)
    return all(words.search(facts) for words in needs)


def possible_roles(facts: str) -> list[Role]:
    """The part of the list worth asking about, in list order."""
    return [
        r for r in get_taxonomy().roles
        if (r.entity not in _RES or _RES[r.entity].search(facts)) and _allowed(r, facts)
    ]
