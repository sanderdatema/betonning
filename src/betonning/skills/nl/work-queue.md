# Werkvoorraad

WANNEER TE GEBRUIKEN: Bij het kiezen van het volgende ticket in een toegestane projectreeks.

## Stappen
1. Bekijk `get_work_queue(project="DEMO")` voor beschikbaar werk, voorwaarden, menselijke overdrachten en cycli; aantallen omvatten het hele project.
2. Lees `get_next_item(project="DEMO")`, de reden, het plan, de guardrails en afhankelijkheidsstatussen. Controleer de actuele toewijzing en discussie vóór de start.
3. Start alleen binnen de afgesproken scope en zet het ticket in uitvoering wanneer toegestaan werk begint. Vernieuw de voorraad na elke afronding.

Controleer bij een door een mens vrijgegeven werkpakket de selectie, vervaldatum, uitsluitingen en stopvoorwaarden via `get_work_package`. Bekijk de reikwijdte en reden van een pauze via `list_project_decisions`. Voer bij een blokkade alleen expliciet toegestane voorbereiding uit.

Gebruik `get_work_queue(detail="execution")` voor een revisie. Geef die bij de volgende lezing mee als `previous_revision`. Vervang de hele lijst bij `full`. Verwerk anders `added`, `changed` en `removed` en volg `order`. Vervang altijd de tellingen en stopvoorwaarden. Gebruik `resume_project` bij hervatten om herstelpunten, afwijkingen, open controles en uitrolbewijs te vergelijken. Controleer vóór de start het actualiteitsadvies in `get_work_context`.

## Valkuilen en afronding
Beide aanroepen zijn alleen-lezen en claimen niets. `parallel_possible` betreft alleen vastgelegde harde afhankelijkheden: controleer zelf gedeelde bestanden en conflicten. Stop als `item` null is, de scope klaar is of menselijke input nodig is; promoveer backlog niet automatisch.
