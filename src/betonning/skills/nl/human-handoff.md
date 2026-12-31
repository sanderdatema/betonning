# Menselijke overdracht

WANNEER TE GEBRUIKEN: Als een menselijk besluit, expliciet testmoment of overdracht naar een andere sessie nodig is.

## Stappen
1. Zet achtergrond in een comment; stel één beknopte alinea van maximaal 300 tekens met reden en verwacht besluit: `ask_question(ref="DEMO-1", question_md="@reviewer Welk label moet verschijnen?", recommended_answer="Verder", options=["Verder", "Doorgaan"])`. Kopieer bij meerkeuze exact een optie; gebruik expliciet null zonder aanbeveling.
2. Gebruik voor hertoewijzing `update_item(ref="DEMO-1", assignee="reviewer", handover_md="Beoordeel het label en kies de bedoelde tekst.")`. Een overdracht is één alinea van maximaal 300 tekens. Laat onvoltooid werk tijdens het wachten op todo staan.
3. Alleen een mens kan een bestaande `human_test_by` wijzigen of wissen; reserveer dit voor expliciete testmomenten of noodzakelijk menselijk oordeel. Dien bij deze instelling in met `update_item(ref="DEMO-1", state="done", handover_md="Open het formulier, verstuur geldige gegevens en controleer het succesbericht.")`.

Bij een afgesproken blinde vergelijking gebruikt de toegewezen agent vóór overdracht `configure_assessment`. Kies neutrale bestandsnamen voor bijlagen en houd de antwoordsleutel buiten de reacties. De aangewezen tester dient één antwoord in en beslist daarna over goedkeuring.

## Valkuilen en afronding
Stop de reeks bij `human_test_pending`. De toegewezen tester kan de afronding goedkeuren of kiezen voor **Afkeuren en terugsturen** met feedback. Lees na terugsturen eerst de feedback en werkcontext opnieuw. Draai automatische hertoewijzing door een vraag niet zelf terug. Controleer bestaande vragen vóór een nieuwe sessieoverdracht en voorkom duplicaten.

Controleer de open vragen voordat je om een andere sessie vraagt. Hergebruik een bestaande overdracht. Gebruik anders `request_session_handoff` met de menselijke @handle in `question_md`, de doelsessie in `target`, de reden en een zelfstandig leesbare prompt. Herhaal een ongewijzigd verzoek niet.
