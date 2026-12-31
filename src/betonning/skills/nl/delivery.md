# Oplevering

WANNEER TE GEBRUIKEN: Bij verificatie en registratie van afgerond werk of een latere opleveractie.

## Stappen
1. Controleer het afgesproken gedrag met passende controles; noteer uitkomsten en overgeslagen controles met reden.
2. Gebruik na oplevering `complete_work` waar beschikbaar en toegestaan. Geef resultaat, bestanden, controles en de laatst gecontroleerde contextrevisie mee als `expected_revision`. Controleer de actuele `item`, opgeslagen `comment` en `completion` in het antwoord. Hergebruik bij een herhaling dezelfde idempotentiesleutel. Bij herhaling toont `completion` de eerdere registratie en `item` de huidige status. Geef voor een menselijke test concrete stappen in `handover_md`, controleer de opgeslagen `human_test_handoff` en stop zolang `item.human_test_pending` geldt.
3. Leg bij losse acties resultaat, bestanden en controles met `comment_item` vast vóór `set_state` naar done. Vraag bij `human_test_by` done aan via `update_item` met `handover_md` en wacht op goedkeuring. Lees apart terug na losse acties, bij een conflict of nieuwe informatie, als de bevestiging ontbreekt of als geldende externe instructies het eisen.
4. Noteer daadwerkelijke commits en uitrol- of herstartuitkomsten op elk betrokken ticket. Voor een lokale commit zonder uitrol: `record_delivery(request_id="local-commit-1", refs=["DEMO-1"], commit="<volledige commithash>", environments=[])`; dit registreert een overgeslagen uitrol, geen deployment. Gebruik een uniek request-ID en hergebruik dat bij herhaling. Gebruik `record_delivery` voor uitrollen en controleer met `list_deliveries` de commit en eventuele omgevingscontroles. Laat gesloten tickets gesloten. Lees elk ticket na de laatste wijziging terug.

Registreer elke evaluatiebevinding met `record_finding` en een stabiele request_id. Lees bij werk met evaluatiebevindingen vóór afronding `list_evaluations` met status open en vermeld open punten in de overdracht. Een mens beslist over opvolging. Een nieuw vervolgticket wacht in de backlog op vrijgave.

## Valkuilen en afronding
Claim geen niet-uitgevoerde controles of onbevestigde deployment. Inactief onvoltooid werk hoort op todo met vervolgactie en eigenaar. Meld de bevestigde status en eventuele mislukte teruglezing.
