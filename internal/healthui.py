"""
franchises.py - what "Marvel", "DC", "Bond"... mean, for the Browse search.

YTS can only search titles, actors and directors: it has no idea that Iron Man is "Marvel".  So for a
handful of well-known umbrellas we keep a list of searches (a title word plus a pattern the result's
title must match, so 'Thor' never lets 'Thorn' in).  The Browse page runs them one after another and
shows the films as they arrive.

To teach it another franchise, add an entry to FRANCHISES (aliases = what people type, searches =
S(search word, title pattern)) - nothing else needs to change.
"""
import re


def S(term, accept=None, reject=None, min_year=None, max_year=None):
    """One search: ask YTS for `term`, keep results whose title matches `accept` (and not `reject`)."""
    return {"term": term,
            "accept": re.compile(accept, re.I) if accept else None,
            "reject": re.compile(reject, re.I) if reject else None,
            "min": min_year, "max": max_year}


def accepts(spec, movie):
    """Does this YTS movie belong to the search `spec`?"""
    titles = [t.lower() for t in (movie.get("title_english"), movie.get("title")) if t]
    if not titles:
        return False
    if spec["accept"] and not any(spec["accept"].search(t) for t in titles):
        return False
    if spec["reject"] and any(spec["reject"].search(t) for t in titles):
        return False
    try:
        yr = int(movie.get("year") or 0)
    except (TypeError, ValueError):
        yr = 0
    if spec["min"] and yr and yr < spec["min"]:
        return False
    if spec["max"] and yr and yr > spec["max"]:
        return False
    return True


# ── the umbrellas ───────────────────────────────────────────────────────
FRANCHISES = [
    {"label": "Marvel",
     "aliases": ["marvel", "marvel movies", "marvel films", "marvel studios", "marvel comics", "mcu",
                 "marvel cinematic universe", "marvel universe"],
     "searches": [
         S("Avengers", r"^(the )?avengers(:|$)|^(ultimate|next) avengers|avengers confidential"),
         S("Iron Man", r"^iron man( [23]|:|$)"),
         S("Spider-Man", r"spider-?man|spider man"),
         S("Thor", r"^thor(:|$)", reject=r"hammer of the gods"),
         S("Captain America", r"^captain america"),
         S("Guardians of the Galaxy", r"guardians of the galaxy"),
         S("Black Panther", r"^black panther"),
         S("Doctor Strange", r"^doctor strange"),
         S("Deadpool", r"^deadpool"),
         S("Ant-Man", r"^ant-man"),
         S("Captain Marvel", r"^captain marvel$", min_year=2019),
         S("The Marvels", r"^the marvels$", min_year=2023),
         S("Black Widow", r"^black widow$", min_year=2021),
         S("Shang-Chi", r"shang-chi"),
         S("Eternals", r"^eternals$", min_year=2021),
         S("Hulk", r"^(the incredible )?hulk$"),
         S("X-Men", r"x-?men|^x2$"),
         S("Wolverine", r"^the wolverine$"),
         S("Logan", r"^logan$", min_year=2017),
         S("Fantastic Four", r"fantastic four|fant4stic"),
         S("Venom", r"^venom(:|$)", min_year=2018),
         S("Thunderbolts", r"^thunderbolts"),
         S("Blade", r"^blade( ii|:|$)"),
         S("Daredevil", r"^daredevil$"),
         S("Punisher", r"punisher"),
         S("Ghost Rider", r"^ghost rider"),
         S("Dark Phoenix", r"^dark phoenix$", min_year=2019),
         S("New Mutants", r"^the new mutants$", min_year=2020),
         S("Morbius", r"^morbius$"),
         S("Kraven", r"^kraven the hunter$"),
         S("Madame Web", r"^madame web$"),
         S("Marvel", r"\bmarvel\b", reject=r"adventures of captain marvel"),
     ]},

    {"label": "DC",
     "aliases": ["dc", "dc comics", "dc movies", "dc films", "dceu", "dcu", "dc extended universe",
                 "dc universe", "dc studios", "dc comics movies"],
     "searches": [
         S("Batman", r"\bbatman\b"),
         S("The Dark Knight", r"^the dark knight"),
         S("Superman", r"\bsuperman\b"),
         S("Man of Steel", r"^man of steel$"),
         S("Wonder Woman", r"^wonder woman"),
         S("Justice League", r"justice league"),
         S("Aquaman", r"^aquaman"),
         S("Shazam", r"^shazam"),
         S("Suicide Squad", r"suicide squad"),
         S("Joker", r"^joker(:|$)", min_year=2019),
         S("Birds of Prey", r"birds of prey"),
         S("The Flash", r"^the flash$", min_year=2023),
         S("Black Adam", r"^black adam$"),
         S("Blue Beetle", r"^blue beetle$"),
         S("Green Lantern", r"^green lantern"),
         S("Watchmen", r"^watchmen$"),
         S("V for Vendetta", r"^v for vendetta$"),
         S("Constantine", r"^constantine"),
         S("Catwoman", r"^catwoman$"),
         S("Swamp Thing", r"^swamp thing"),
         S("Teen Titans", r"teen titans"),
         S("Super-Pets", r"dc league of super-pets"),
         S("Supergirl", r"^supergirl$"),
         S("Jonah Hex", r"^jonah hex$"),
     ]},

    {"label": "Star Wars",
     "aliases": ["star wars", "starwars", "star wars movies", "star wars saga"],
     "searches": [
         S("Star Wars", r"star wars"),
         S("Empire Strikes Back", r"empire strikes back"),
         S("Return of the Jedi", r"return of the jedi"),
         S("Phantom Menace", r"phantom menace"),
         S("Attack of the Clones", r"attack of the clones"),
         S("Revenge of the Sith", r"revenge of the sith"),
         S("Rogue One", r"rogue one"),
     ]},

    {"label": "Harry Potter",
     "aliases": ["harry potter", "wizarding world", "hogwarts", "fantastic beasts", "harry potter movies"],
     "searches": [S("Harry Potter", r"harry potter"), S("Fantastic Beasts", r"fantastic beasts")]},

    {"label": "Middle-earth",
     "aliases": ["lord of the rings", "lotr", "middle earth", "middle-earth", "tolkien", "the hobbit", "hobbit"],
     "searches": [S("Lord of the Rings", r"lord of the rings"), S("The Hobbit", r"^the hobbit")]},

    {"label": "James Bond",
     "aliases": ["james bond", "007", "bond", "bond movies", "james bond movies", "007 movies"],
     "searches": [
         S("Dr. No", r"^dr\.? ?no$"), S("From Russia with Love", r"^from russia with love$"),
         S("Goldfinger", r"^goldfinger$"), S("Thunderball", r"^thunderball$"),
         S("You Only Live Twice", r"^you only live twice$"),
         S("On Her Majesty's Secret Service", r"majesty'?s secret service"),
         S("Diamonds Are Forever", r"^diamonds are forever$"), S("Live and Let Die", r"^live and let die$"),
         S("The Man with the Golden Gun", r"^the man with the golden gun$"),
         S("The Spy Who Loved Me", r"^the spy who loved me$"), S("Moonraker", r"^moonraker$"),
         S("For Your Eyes Only", r"^for your eyes only$"), S("Octopussy", r"^octopussy$"),
         S("A View to a Kill", r"^a view to a kill$"), S("The Living Daylights", r"^the living daylights$"),
         S("Licence to Kill", r"^licen[cs]e to kill$"), S("GoldenEye", r"^goldeneye$"),
         S("Tomorrow Never Dies", r"^tomorrow never dies$"),
         S("The World Is Not Enough", r"^the world is not enough$"),
         S("Die Another Day", r"^die another day$"), S("Casino Royale", r"^casino royale$"),
         S("Quantum of Solace", r"^quantum of solace$"), S("Skyfall", r"^skyfall$"),
         S("Spectre", r"^spectre$", min_year=2015), S("No Time to Die", r"^no time to die$"),
         S("Never Say Never Again", r"^never say never again$"),
     ]},

    {"label": "Fast & Furious",
     "aliases": ["fast and furious", "fast furious", "fast & furious", "the fast and the furious", "fast saga"],
     "searches": [
         S("Fast", r"fast (&|and) (the )?furious|2 fast 2 furious|^fast five$|^fast x$|^fast & furious"),
         S("Furious", r"furious 7|furious 6|fate of the furious|2 fast 2 furious|tokyo drift"),
         S("F9", r"^f9"),
         S("Hobbs", r"hobbs (&|and) shaw"),
     ]},

    {"label": "Pixar",
     "aliases": ["pixar", "pixar movies", "pixar films", "pixar animation"],
     "searches": [
         S("Toy Story", r"^toy story"), S("Finding", r"^finding (nemo|dory)$"),
         S("Incredibles", r"incredibles"), S("Inside Out", r"^inside out"),
         S("Monsters", r"^monsters,? inc\.?$|^monsters university$"), S("Coco", r"^coco$", min_year=2017),
         S("Ratatouille", r"^ratatouille$"), S("WALL-E", r"^wall[-·. ]?e$"),
         S("tt1049413", r"^up$"), S("Cars", r"^cars( [23])?$"), S("Soul", r"^soul$", min_year=2020),
         S("Onward", r"^onward$", min_year=2020), S("Luca", r"^luca$", min_year=2021),
         S("Turning Red", r"^turning red$"), S("Brave", r"^brave$", min_year=2012),
         S("A Bug's Life", r"^a bug'?s life$"), S("Lightyear", r"^lightyear$", min_year=2022),
         S("Elemental", r"^elemental$", min_year=2023), S("The Good Dinosaur", r"^the good dinosaur$"),
     ]},

    {"label": "Studio Ghibli",
     "aliases": ["studio ghibli", "ghibli", "ghibli movies", "miyazaki movies"],
     "searches": [
         S("Spirited Away", r"^spirited away$"), S("My Neighbor Totoro", r"^my neighbou?r totoro$"),
         S("Princess Mononoke", r"^princess mononoke$"), S("Howl's Moving Castle", r"^howl'?s moving castle$"),
         S("Kiki's Delivery Service", r"^kiki'?s delivery service$"), S("Castle in the Sky", r"^castle in the sky$"),
         S("Ponyo", r"^ponyo$"), S("The Wind Rises", r"^the wind rises$"),
         S("Grave of the Fireflies", r"^grave of the fireflies$"), S("Porco Rosso", r"^porco rosso$"),
         S("Whisper of the Heart", r"^whisper of the heart$"), S("The Cat Returns", r"^the cat returns$"),
         S("Arrietty", r"arrietty"), S("From Up on Poppy Hill", r"poppy hill"),
         S("Princess Kaguya", r"princess kaguya"), S("When Marnie Was There", r"^when marnie was there$"),
         S("Pom Poko", r"^pom poko$"), S("Only Yesterday", r"^only yesterday$", max_year=2016),
         S("The Boy and the Heron", r"^the boy and the heron$"), S("Nausica", r"nausica"),
         S("Earthsea", r"^tales from earthsea$"), S("Earwig", r"^earwig and the witch$"),
     ]},
]

# typed spelling -> what YTS' title search needs ("ironman" would find nothing; its title is "Iron Man")
REDIRECTS = {
    "ironman": "Iron Man", "iron man": "Iron Man", "spiderman": "Spider-Man", "spider man": "Spider-Man",
    "xmen": "X-Men", "x men": "X-Men", "antman": "Ant-Man", "ant man": "Ant-Man",
    "spiderverse": "Spider-Verse", "spider verse": "Spider-Verse", "wall e": "WALL-E", "walle": "WALL-E",
    "dr strange": "Doctor Strange", "guardians of the galaxy": "Guardians of the Galaxy",
    "lotr": "Lord of the Rings", "john wick": "John Wick", "mission impossible": "Mission: Impossible",
    "jurassic park": "Jurassic", "jurassic world": "Jurassic",
}

# typed word -> YTS genre
GENRES = {
    "action": "Action", "adventure": "Adventure", "animation": "Animation", "animated": "Animation",
    "biography": "Biography", "biopic": "Biography", "comedy": "Comedy", "comedies": "Comedy",
    "crime": "Crime", "documentary": "Documentary", "documentaries": "Documentary", "drama": "Drama",
    "family": "Family", "fantasy": "Fantasy", "film noir": "Film-Noir", "noir": "Film-Noir",
    "history": "History", "historical": "History", "horror": "Horror", "music": "Music",
    "musical": "Musical", "mystery": "Mystery", "romance": "Romance", "romantic": "Romance",
    "sci fi": "Sci-Fi", "scifi": "Sci-Fi", "science fiction": "Sci-Fi", "sport": "Sport", "sports": "Sport",
    "thriller": "Thriller", "war": "War", "western": "Western", "westerns": "Western",
}

_TRAIL = re.compile(r"\s+(movies?|films?|collection|franchise|series|saga)$")
_BY_ALIAS = {}
for _f in FRANCHISES:
    for _a in _f["aliases"]:
        _BY_ALIAS[_a] = _f


def normalize(q):
    """'Marvel Movies!' -> 'marvel movies'  (letters/digits only, single spaces, lower case)."""
    return re.sub(r"[^a-z0-9]+", " ", (q or "").lower()).strip()


def match(q):
    """The franchise entry the typed text stands for, or None.  Whole-text match only, so
    'dc' is DC Comics but 'dcoy' is just a title."""
    n = normalize(q)
    return _BY_ALIAS.get(n) or _BY_ALIAS.get(_TRAIL.sub("", n))


def core(q):
    """The typed text without a trailing 'movies' / 'films' / 'collection' ('Marvel Movies!' -> 'marvel')."""
    return _TRAIL.sub("", normalize(q))


def genre_of(q):
    n = normalize(q)
    return GENRES.get(n) or GENRES.get(_TRAIL.sub("", n))


def redirect(q):
    return REDIRECTS.get(normalize(q))
