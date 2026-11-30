"""Construcción de consultas específicas por motor científico.

Este módulo es el único responsable de traducir la consulta booleana genérica
(definida en ``dict.py``, la fuente de verdad) al lenguaje de consulta propio
de cada API.

Los fetchers reciben esa consulta genérica y la delegan aquí: no conocen ningún
detalle de sintaxis. El principio es:

    dict.py  ->  query_builder.py  ->  fetchers  ->  pipeline

Para soportar una nueva API solo es necesario implementar un nuevo builder
(su término + su ``build_*_query``), sin tocar el resto del proyecto.

Formato de entrada soportado (el generado por ``dict.py``)::

    (t1 OR t2 OR "frase l") AND (t3 OR t4) AND ...

Los términos se almacenan limpios (sin wildcards) en ``dict.py``; cada builder
decide cómo expresarlos según las reglas de su API.
"""

from __future__ import annotations

from collections.abc import Callable

#: Función que, dado un término limpio, devuelve su representación para un API.
TermFn = Callable[[str], str]


def _crossref_term(term: str) -> str:
    """polyester -> polyester* ; las frases se mantienen entrecomilladas.

    Si el término ya viene entrecomillado por el usuario, se respeta
    (coincidencia exacta) y no se agrega wildcard.
    """
    if term.startswith('"') and term.endswith('"'):
        return term
    return f'"{term}"' if " " in term else f"{term}*"


def _openalex_term(term: str) -> str:
    """Sin wildcards: los términos simples quedan planos y las frases entrecomilladas.

    Si el término ya viene entrecomillado por el usuario, se respeta.
    """
    if term.startswith('"') and term.endswith('"'):
        return term
    if " " in term or "(" in term:
        return f'"{term}"'
    return term


def _pubmed_term(term: str) -> str:
    """polyester -> polyester[Title/Abstract] ; frases: "..."[Title/Abstract].

    Si el término ya viene entrecomillado por el usuario, se agrega el campo
    sin duplicar comillas.
    """
    if term.startswith('"') and term.endswith('"'):
        return f'{term}[Title/Abstract]'
    if " " in term:
        return f'"{term}"[Title/Abstract]'
    return f"{term}[Title/Abstract]"


def _springer_term(term: str) -> str:
    """Sintaxis booleana compatible con Springer (sin wildcards).

    Si el término ya viene entrecomillado por el usuario, se respeta.
    """
    if term.startswith('"') and term.endswith('"'):
        return term
    return f'"{term}"' if " " in term else term


def _elsevier_term(term: str) -> str:
    """Scopus/ScienceDirect: campo TITLE-ABS-KEY.

    Si el término ya viene entrecomillado por el usuario, se respeta.
    """
    if term.startswith('"') and term.endswith('"'):
        return f"TITLE-ABS-KEY({term})"
    inner = f'"{term}"' if " " in term else term
    return f"TITLE-ABS-KEY({inner})"


def _semanticscholar_term(term: str) -> str:
    """Búsqueda por relevancia de Semantic Scholar; frases entrecomilladas.

    Si el término ya viene entrecomillado por el usuario, se respeta.
    """
    if term.startswith('"') and term.endswith('"'):
        return term
    return f'"{term}"' if " " in term else term


def _europepmc_term(term: str) -> str:
    """EuropePMC: campo TITLE_ABS con soporte de frases.

    Si el término ya viene entrecomillado por el usuario, se respeta.
    """
    if term.startswith('"') and term.endswith('"'):
        return f'TITLE_ABS:{term}'
    return f'TITLE_ABS:"{term}"' if " " in term else f"TITLE_ABS:{term}"


class _ParseError(ValueError):
    """La consulta no tiene una estructura booleana válida."""


_OPERATORS = {"AND", "OR"}


def _tokenize(query: str) -> list[tuple[str, str]]:
    """Divide la consulta en tokens ``(kind, value)``.

    ``kind`` es ``"("``, ``")"``, ``"op"`` o ``"term"``. Las palabras
    consecutivas forman un único término (``food packaging``). Los paréntesis
    pegados a una palabra (``poly(lactic acid)``) forman parte del término.
    Las comillas delimitan frases que pueden contener operadores.
    """
    tokens: list[tuple[str, str]] = []
    words: list[str] = []

    def flush() -> None:
        if words:
            tokens.append(("term", " ".join(words)))
            words.clear()

    i, n = 0, len(query)
    while i < n:
        ch = query[i]
        if ch.isspace():
            i += 1
        elif ch == '"':
            end = query.find('"', i + 1)
            if end == -1:
                raise _ParseError("comilla sin cerrar")
            flush()
            tokens.append(("term", query[i:end + 1]))
            i = end + 1
        elif ch == "(":
            flush()
            tokens.append(("(", ch))
            i += 1
        elif ch == ")":
            flush()
            tokens.append((")", ch))
            i += 1
        else:
            start, depth = i, 0
            while i < n:
                c = query[i]
                if c == "(":
                    depth += 1
                elif c == ")":
                    if depth == 0:
                        break
                    depth -= 1
                elif c.isspace() and depth == 0:
                    break
                elif c == '"' and depth == 0:
                    break
                i += 1
            if depth:
                raise _ParseError("paréntesis sin cerrar dentro de un término")
            word = query[start:i]
            if word in _OPERATORS:
                flush()
                tokens.append(("op", word))
            else:
                words.append(word)
    flush()
    return tokens


class _Parser:
    """Parser descendente: ``OR`` tiene menor precedencia que ``AND``.

    Cada nodo se devuelve ya en forma normal conjuntiva: una lista de
    cláusulas, donde cada cláusula es una lista de términos unidos por OR.
    """

    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.pos = 0

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def parse(self) -> list[list[str]]:
        cnf = self._or_expr()
        if self._peek() is not None:
            raise _ParseError("tokens sobrantes")
        return cnf

    def _or_expr(self) -> list[list[str]]:
        cnf = self._and_expr()
        while self._peek() == ("op", "OR"):
            self.pos += 1
            right = self._and_expr()
            cnf = [_merge_terms(a, b) for a in cnf for b in right]
        return cnf

    def _and_expr(self) -> list[list[str]]:
        cnf = self._atom()
        while self._peek() == ("op", "AND"):
            self.pos += 1
            cnf = cnf + self._atom()
        return cnf

    def _atom(self) -> list[list[str]]:
        token = self._peek()
        if token is None:
            raise _ParseError("fin inesperado")
        kind, value = token
        self.pos += 1
        if kind == "term":
            return [[value]]
        if kind == "(":
            cnf = self._or_expr()
            if self._peek() != (")", ")"):
                raise _ParseError("paréntesis sin cerrar")
            self.pos += 1
            return cnf
        raise _ParseError(f"token inesperado: {value}")


def _merge_terms(a: list[str], b: list[str]) -> list[str]:
    """Une dos cláusulas OR conservando el orden y sin duplicados."""
    merged = list(a)
    for term in b:
        if term not in merged:
            merged.append(term)
    return merged


def parse_boolean_query(query: str, preserve_quotes: bool = False) -> list[list[str]]:
    """Convierte una consulta booleana genérica en grupos de términos limpios.

    Formato soportado (el que genera ``dict.py`` y el constructor visual)::

        (a OR "b c" OR d) AND (e OR f) AND ...
        (a OR b) OR (c OR d)

    Respeta paréntesis anidados, ``AND`` y ``OR`` (en mayúsculas; ``AND``
    tiene mayor precedencia) y frases entrecomilladas. El resultado está en
    forma normal conjuntiva: una lista de grupos unidos por AND, cada uno con
    términos unidos por OR. Por ejemplo ``[["a", "b c", "d"], ["e", "f"]]``;
    un OR entre grupos produce un único grupo con todos sus términos.

    Si la entrada no es parseable (paréntesis o comillas sin cerrar) devuelve
    una lista vacía y quien llame degrada elegantemente.

    Si ``preserve_quotes`` es True, conserva las comillas de los términos
    (útil para búsquedas libres donde el usuario indica coincidencia exacta).
    """
    if not query or not isinstance(query, str):
        return []
    try:
        cnf = _Parser(_tokenize(query)).parse()
    except _ParseError:
        return []
    groups: list[list[str]] = []
    for clause in cnf:
        group = _clean_group(clause, preserve_quotes)
        if group:
            groups.append(group)
    return groups


def _clean_group(terms: list[str], preserve_quotes: bool = False) -> list[str]:
    """Normaliza los términos de un grupo OR (comillas opcionales)."""
    cleaned: list[str] = []
    for term in terms:
        term = term.strip()
        if not preserve_quotes:
            term = term.strip('"').strip()
        if term and term not in cleaned:
            cleaned.append(term)
    return cleaned


def _render_boolean(query: str, term_fn: TermFn, preserve_quotes: bool = False) -> str:
    """Renderiza cada grupo con ``term_fn`` y une los grupos con ``AND``.

    Si la consulta no es parseable, devuelve la entrada intacta (degradación
    elegante, nunca una consulta vacía o inválida).
    """
    groups = parse_boolean_query(query, preserve_quotes)
    if not groups:
        return query
    rendered: list[str] = []
    for group in groups:
        rendered.append("(" + " OR ".join(term_fn(term) for term in group) + ")")
    return " AND ".join(rendered)


def build_crossref_query(query: str, preserve_quotes: bool = False) -> str:
    """Traduce la consulta genérica a sintaxis Crossref (wildcards)."""
    return _render_boolean(query, _crossref_term, preserve_quotes)


def build_openalex_query(query: str, preserve_quotes: bool = False) -> str:
    """Traduce la consulta genérica a sintaxis OpenAlex (sin wildcards).

    OpenAlex no soporta wildcards dentro de frases; se degradan eliminándolos.
    La salida nunca produce HTTP 400 (parentesís equilibrados, sin ``*``).
    """
    return _render_boolean(query, _openalex_term, preserve_quotes)


def build_pubmed_query(query: str, preserve_quotes: bool = False) -> str:
    """Traduce la consulta genérica a sintaxis PubMed (Title/Abstract)."""
    return _render_boolean(query, _pubmed_term, preserve_quotes)


def build_springer_query(query: str, preserve_quotes: bool = False) -> str:
    """Traduce la consulta genérica a sintaxis booleana compatible con Springer."""
    return _render_boolean(query, _springer_term, preserve_quotes)


def build_elsevier_query(query: str, preserve_quotes: bool = False) -> str:
    """Traduce la consulta genérica a sintaxis Scopus/ScienceDirect."""
    return _render_boolean(query, _elsevier_term, preserve_quotes)


def _render_s2(query: str, term_fn: TermFn, preserve_quotes: bool = False) -> str:
    """Renderiza grupos con ``term_fn`` usando la sintaxis nativa de Semantic Scholar.

    Semantic Scholar no usa las palabras AND/OR/NOT: los grupos se unen con
    ``+`` (AND), los términos dentro del grupo con ``|`` (OR) y las frases
    quedan entrecomilladas. Ejemplo: ``(a | "b c") + (d | e)``.
    """
    groups = parse_boolean_query(query, preserve_quotes)
    if not groups:
        return query
    rendered = ["(" + " | ".join(term_fn(term) for term in group) + ")" for group in groups]
    return " + ".join(rendered)


def build_semanticscholar_query(query: str, preserve_quotes: bool = False) -> str:
    """Traduce la consulta genérica a sintaxis de Semantic Scholar.

    Válida tanto para ``/paper/search`` como para ``/paper/search/bulk``.
    """
    return _render_s2(query, _semanticscholar_term, preserve_quotes)


def build_europepmc_query(query: str, preserve_quotes: bool = False) -> str:
    """Traduce la consulta genérica a sintaxis de EuropePMC.

    Preparado para un futuro fetcher; aún no se usa en el pipeline.
    """
    return _render_boolean(query, _europepmc_term, preserve_quotes)


def build_lens_query(query: str, preserve_quotes: bool = False) -> str:
    """Traduce la consulta genérica a sintaxis Lens.org (query_string)."""
    return _render_boolean(query, _semanticscholar_term, preserve_quotes)


# Registro extensible: agregar una nueva API = registrar aquí su builder.
BUILDERS: dict[str, Callable[..., str]] = {
    "Crossref": build_crossref_query,
    "OpenAlex": build_openalex_query,
    "PubMed": build_pubmed_query,
    "Springer": build_springer_query,
    "Elsevier": build_elsevier_query,
    "MDPI": build_openalex_query,  # MDPI usa OpenAlex API
    "SemanticScholar": build_semanticscholar_query,
    "Lens": build_semanticscholar_query,  # Lens usa sintaxis similar
    "EuropePMC": build_europepmc_query,
}


def build_query(source: str, query: str, preserve_quotes: bool = False) -> str:
    """Traduce ``query`` usando el builder registrado para ``source``.

    Si ``source`` no está registrado, devuelve la consulta intacta, de modo que
    un API nuevo sin builder propio sigue funcionando con la sintaxis genérica.
    """
    builder = BUILDERS.get(source)
    return builder(query, preserve_quotes) if builder is not None else query
