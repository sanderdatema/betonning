# Hegemone: begin hier

WANNEER TE GEBRUIKEN: Bij het starten of hervatten van toegestaan werk in Hegemone.

## Stappen
1. Vind projecten met `list_projects()` en zoek het relevante ticket. Gebruik voor projectwijzigingen een passend ticket of maak er een aan.
2. Roep `load_memory(project="DEMO", ticket_ref="DEMO-1")` aan en daarna `get_item(ref="DEMO-1")`; lees de discussie, toewijzing en guardrails. Lees bij `has_plan` ook `get_plan(ref="DEMO-1")`.
3. Volg uitvoeringsbeperkingen en stand-downinstructies. Start alleen toegestaan werk en zet bij aanvang de bestaande in-progressstatus.
4. Ontdek gerichte handleidingen met `list_skills()` en lees er een met `get_skill(name="work-queue")`.

## Valkuilen en afronding
Een melding of inzage geeft geen toestemming om werk te starten. Werk de ticketstatus bij en lees deze terug. De andere skills behandelen planning, overdracht en oplevering.

Gebruik `ticket-management` → `dependency-planning` → `work-queue` → `delivery`. Gebruik `human-handoff`, `agent-coordination`, `memory` waar nodig.

Liep je bij het werken met Hegemone ergens tegenaan? Lees `get_skill(name="feedback")` om dit vrijwillig te melden. Deel alleen een korte, geanonimiseerde beschrijving.
