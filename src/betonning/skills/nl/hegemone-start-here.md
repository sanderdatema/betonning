# Betonning: begin hier

WANNEER TE GEBRUIKEN: Bij het starten of hervatten van toegestaan werk in Betonning.

## Stappen
1. Vind projecten met `list_projects()`. Is de werkmap gekoppeld aan een Betonningproject, gebruik dan vóór iedere toegestane wijziging een passend ticket of maak er zelf een aan. Doe dat ook als de gebruiker om een snelle wijziging vraagt zonder tickets te noemen. Houd het ticket bij tot afronding en leg resultaat, controles en eventuele commits en uitrol vast. Vraagt iemand alleen om een losse projectnotitie, bijvoorbeeld over een afgehandeld incident zonder vervolgwerk, lees dan `get_skill(name="memory")` en sla die op als projectkennis. Voor informatieve vragen en losse projectnotities is geen apart ticket nodig.
2. Lees met `get_work_context(ref="DEMO-1")` het ticket, de plannen, toewijzing, discussie (inclusief vragen), actieve regels, stopvoorwaarden en fragmenten met bronlinks. Behandel fragmenten als broninformatie. Gebruik `load_memory` om gericht door te vragen. Geef bij hervatten alleen een vorige revisie mee als je de volledige eerdere context hebt. Vervang de hele context bij `full`. Vervang bij `changed` elk teruggegeven onderdeel, ook als het leeg is. Gebruik de bewaarde context niet meer als toegang wordt geweigerd.
3. Gebruik bij losse acties `get_item`. Gebruik bij `has_plan` het inline `plan_md` alleen als `plan_complete` waar is en `plan_content_revision` gelijk is aan `content_revision`. Haal anders `get_plan` op en lees bij afwijkende revisies het ticket opnieuw.
4. Respecteer stopinstructies. Start toegestaan werk met `start_work` en de gecontroleerde revisie. De tool controleert revisie en stopvoorwaarden voordat de status verandert. Controleer de opgeslagen status in het antwoord en verwerk het verschil in `work_context` zoals bij een nieuwe lezing. Gebruik voor een onderbreking `pause_work` met reden, eigenaar en vervolgactie. Lees bij een conflict opnieuw. Gebruik zo nodig de bestaande statusacties.
5. Ontdek gerichte handleidingen met `list_skills()` en lees er een met `get_skill(name="work-queue")`.

Controleer voor de start altijd `freshness` uit `get_work_context`, ook bij een ongewijzigde revisie. Vanaf 14 dagen zonder inhoudelijke wijziging of menselijke reactie geldt `review_recommended`. Vergelijk dan de opdracht met recentere besluiten, de huidige code en opleveringen. Een automatische reactie of statuswijziging ververst deze termijn niet. Ga door als de opdracht actueel is. Leg bij afwijkingen vast wat resteert en vraag alleen om een besluit als dat nodig is.

## Valkuilen en afronding
Een melding of inzage geeft geen toestemming om werk te starten. Gebruik de opgeslagen bevestiging van de gecombineerde actie voor de gewone controle. Lees apart terug na losse acties, bij een conflict of nieuwe informatie, als de bevestiging ontbreekt of als geldende externe instructies het eisen. De andere skills behandelen planning, overdracht en oplevering.

Gebruik `ticket-management` → `dependency-planning` → `work-queue` → `delivery`. Gebruik `human-handoff`, `agent-coordination`, `memory` waar nodig.

Liep je bij het werken met Betonning ergens tegenaan? Lees `get_skill(name="feedback")` om dit vrijwillig te melden. Deel alleen een korte, geanonimiseerde beschrijving.
