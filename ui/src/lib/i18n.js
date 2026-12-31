import apiErrors from '../../../src/betonning/api_errors.json' with { type: 'json' };
// Gedeelde catalogus: Engelse fallback, geen credentials in taalvoorkeuren.
import { tourPracticeMessages } from './tourPracticeMessages.js';
import { uiMessages } from './uiMessages.js';
import { wikiMessages } from './wikiMessages.js';
import { projectMessages } from './projectMessages.js';
import { adminMessages } from './adminMessages.js';
import { dailyMessages } from './dailyMessages.js';
import { writable, derived } from 'svelte/store';

export const LOCALE_KEY = 'hegemone_locale';
export const catalogs = {
  en: {
    ...Object.fromEntries(Object.entries(apiErrors).map(([code, entry]) => [`api.${code}`, entry.en])),
    ...dailyMessages.en,
    ...adminMessages.en,
    ...projectMessages.en,
    ...wikiMessages.en,
    ...uiMessages.en,
    ...tourPracticeMessages.en,
    'login.intro': 'Enter your API key. Your browser keeps only a secure session.',
    'login.signIn': 'Sign in', 'login.key': 'API key',
    'rules.tasks': 'Applies to tickets',
    'rules.taskCount': 'Matching tickets: {count}',
    'rules.backToRule': 'Back to guardrail {ref}',
    'rules.noTasks': 'No matching tickets.',
    'rules.allTasks': 'View all {count} tickets',
    'rules.open': 'Open guardrail',
    'rules.new': 'New guardrail',
    'rules.activeHeading': 'Active guardrail',
    'rules.searchRules': 'Search guardrails',
    'rules.archived': 'Archived',
    'rules.title': 'Guardrails',
    'rules.task': 'Task',
    'rules.rule': 'Guardrail',
    'rules.type': 'Type',
    'rules.scope': 'Scope',
    'rules.project': 'Entire project',
    'rules.labels': 'Selected labels',
    'rules.emptyLabels': 'No labels selected (matches no tasks)',
    'rules.status': 'Status',
    'rules.all': 'All',
    'rules.active': 'Active',
    'rules.lifted': 'Lifted',
    'rules.concept': 'Concept',
    'rules.search': 'Search title or reference',
    'rules.empty': 'No guardrails found',
    'rules.origin': 'Originating task',
    'rules.applicable': 'Applicable guardrails',
    'rules.createFrom': 'Create a separate guardrail',
    'rules.rejected': 'Declined',
    'rules.text': 'Rule text (up to 1,000 characters)',
    'rules.noImages': 'Remove images before saving a guardrail.',
    'nav.board': 'Board', 'nav.list': 'List',
    'nav.navigation': 'Navigation', 'nav.tickets': 'Tickets', 'nav.inbox': 'Inbox',
    'nav.groupTickets': 'Group tickets', 'nav.projectPicker': 'Projects',
    'board.noMatches': 'No tickets match these filters.',
    'board.noLoadedMatches': 'None of the loaded tickets match these filters.',
    'board.noTickets': 'This project has no tickets yet.',
    'board.loadFailed': 'Tickets could not be loaded.',
    'board.cardDetails': 'Details',
    'nav.activity': 'Activity', 'nav.view': 'View',
    'nav.search': 'Search', 'nav.more': 'More actions', 'nav.newTicket': 'New ticket',
    'nav.projectActions': 'Project', 'nav.siteActions': 'Site',
    'nav.project': 'Project', 'nav.projectSettings': 'Project settings',
    'nav.projects': 'Manage projects', 'nav.agents': 'Agents & users',
    'nav.triage': 'Chat with triage', 'nav.deliveries': 'Webhook deliveries',
    'nav.mySettings': 'My settings', 'nav.myTickets': 'My tickets',
    'nav.logout': 'Sign out', 'nav.selectMany': 'Select multiple',
    'nav.endSelection': 'End selection', 'nav.live': 'Automatic updates active',
    'nav.offline': 'Automatic updates interrupted', 'nav.theme': 'Theme',
    'theme.system': 'System', 'theme.light': 'Light', 'theme.dark': 'Dark',
    'filter.clear': 'Clear all', 'filter.title': 'Filters',
    'inbox.unread': '{count} unread', 'language.label': 'Language in this browser',
  },
  nl: {
    ...Object.fromEntries(Object.entries(apiErrors).map(([code, entry]) => [`api.${code}`, entry.nl])),
    ...dailyMessages.nl,
    ...adminMessages.nl,
    ...projectMessages.nl,
    ...wikiMessages.nl,
    ...uiMessages.nl,
    ...tourPracticeMessages.nl,
    'login.intro': 'Voer je API-key in. Je browser bewaart alleen een beveiligde sessie.',
    'login.signIn': 'Inloggen', 'login.key': 'API-key',
    'rules.tasks': 'Geldt voor tickets',
    'rules.taskCount': 'Bijbehorende tickets: {count}',
    'rules.backToRule': 'Terug naar guardrail {ref}',
    'rules.noTasks': 'Geen bijbehorende tickets.',
    'rules.allTasks': 'Bekijk alle {count} tickets',
    'rules.open': 'Guardrail openen',
    'rules.new': 'Nieuwe guardrail',
    'rules.activeHeading': 'Actieve guardrail',
    'rules.searchRules': 'Zoek in guardrails',
    'rules.archived': 'Gearchiveerd',
    'rules.title': 'Guardrails',
    'rules.task': 'Taak',
    'rules.rule': 'Guardrail',
    'rules.type': 'Type',
    'rules.scope': 'Bereik',
    'rules.project': 'Hele project',
    'rules.labels': 'Geselecteerde labels',
    'rules.emptyLabels': 'Geen labels geselecteerd (geldt voor geen taken)',
    'rules.status': 'Status',
    'rules.all': 'Alles',
    'rules.active': 'Actief',
    'rules.lifted': 'Opgeheven',
    'rules.concept': 'Concept',
    'rules.search': 'Zoek op titel of referentie',
    'rules.empty': 'Geen guardrails gevonden',
    'rules.origin': 'Oorspronkelijke taak',
    'rules.applicable': 'Geldende guardrails',
    'rules.createFrom': 'Maak een aparte guardrail',
    'rules.rejected': 'Afgewezen',
    'rules.text': 'Regeltekst (maximaal 1.000 tekens)',
    'rules.noImages': 'Verwijder de afbeeldingen voordat je een guardrail opslaat.',
    'nav.board': 'Bord', 'nav.list': 'Lijst',
    'nav.navigation': 'Navigatie', 'nav.tickets': 'Tickets', 'nav.inbox': 'Inbox',
    'nav.groupTickets': 'Tickets groeperen', 'nav.projectPicker': 'Projecten',
    'board.noMatches': 'Geen tickets komen overeen met deze filters.',
    'board.noLoadedMatches': 'Geen van de geladen tickets komt overeen met deze filters.',
    'board.noTickets': 'Dit project heeft nog geen tickets.',
    'board.loadFailed': 'Tickets konden niet worden geladen.',
    'board.cardDetails': 'Details',
    'nav.activity': 'Activiteit', 'nav.view': 'Weergave',
    'nav.search': 'Zoeken', 'nav.more': 'Meer acties', 'nav.newTicket': 'Nieuwe ticket',
    'nav.projectActions': 'Project', 'nav.siteActions': 'Site',
    'nav.project': 'Project', 'nav.projectSettings': 'Projectinstellingen',
    'nav.projects': 'Projecten beheren', 'nav.agents': 'Agents & gebruikers',
    'nav.triage': 'Chat met triage', 'nav.deliveries': 'Webhook-leveringen',
    'nav.mySettings': 'Mijn instellingen', 'nav.myTickets': 'Mijn tickets',
    'nav.logout': 'Uitloggen', 'nav.selectMany': 'Meerdere selecteren',
    'nav.endSelection': 'Selectie afsluiten', 'nav.live': 'Automatische updates actief',
    'nav.offline': 'Automatische updates onderbroken', 'nav.theme': 'Thema',
    'theme.system': 'Systeem', 'theme.light': 'Licht', 'theme.dark': 'Donker',
    'filter.clear': 'Wis alles', 'filter.title': 'Filters',
    'inbox.unread': '{count} ongelezen', 'language.label': 'Taal in deze browser',
  },
};

export function readLocale(storage) {
  try {
    const target = storage ?? (typeof localStorage === 'undefined' ? null : localStorage);
    return target?.getItem(LOCALE_KEY) === 'nl' ? 'nl' : 'en';
  }
  catch { return 'en'; }
}
export const locale = writable(readLocale());
export function setLocale(value) {
  const selected = value === 'nl' ? 'nl' : 'en';
  locale.set(selected);
  try { localStorage.setItem(LOCALE_KEY, selected); } catch { /* Opslag is optioneel. */ }
}
export function translate(language, key, params = {}) {
  const message = catalogs[language]?.[key] ?? catalogs.en[key] ?? key;
  return message.replace(/\{([a-zA-Z_]+)\}/g, (match, name) => String(params[name] ?? match));
}
export const t = derived(locale, language => (key, params) => translate(language, key, params));
