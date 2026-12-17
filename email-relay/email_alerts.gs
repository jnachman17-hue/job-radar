/**
 * Handshake + LinkedIn job-alert emails -> Telegram (Google Apps Script, runs
 * in your own Google account).
 *
 * Neither site has an API for this, but both email you saved-search alerts.
 * This script checks Gmail every 10 minutes for new alert emails from either,
 * pulls out the job links, keeps the ones whose titles fit, and sends them to
 * Telegram. It only reads your own inbox; it never logs into either site.
 *
 * Setup (5 minutes):
 *  1. Go to https://script.google.com while signed in to the Gmail that gets
 *     Handshake emails. New project, paste this file, save.
 *  2. Project Settings > Script Properties: add TELEGRAM_BOT_TOKEN and
 *     TELEGRAM_CHAT_ID (same values as the GitHub secrets).
 *  3. Run `setup` once and approve the Gmail permission prompt.
 */

var INCLUDE = /\b(analyst|associate|operations|ops|research|strategy|investment|portfolio|monitoring|credit|markets|trading|risk|hedging|reporting|fund|analytics|ai|automation|fintech|generalist|program|rotational)\b/i;
var EXCLUDE = /\b(senior|sr|vice president|vp|director|principal|head of|lead|staff|manager|engineer|developer|intern|internship|co-op|nurse|teller|recruiter)\b/i;
var SKIP_TEXT = /^(view|apply|see all|see more|unsubscribe|settings|manage|handshake|download|learn more|privacy|help|edit)/i;
var LABEL = 'job-alerts-relayed';
var QUERY = '(from:joinhandshake.com OR from:jobalerts-noreply@linkedin.com OR from:jobs-noreply@linkedin.com) newer_than:2d';

function setup() {
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('relay').timeBased().everyMinutes(10).create();
  GmailApp.getUserLabelByName(LABEL) || GmailApp.createLabel(LABEL);
  relay();
}

function relay() {
  var label = GmailApp.getUserLabelByName(LABEL) || GmailApp.createLabel(LABEL);
  var threads = GmailApp.search(QUERY + ' -label:' + LABEL, 0, 30);
  var props = PropertiesService.getScriptProperties();
  var sent = JSON.parse(props.getProperty('sent') || '{}');

  threads.forEach(function (thread) {
    thread.getMessages().forEach(function (msg) {
      var html = msg.getBody();
      var re = /<a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/gi, m, jobs = [];
      while ((m = re.exec(html)) !== null) {
        var text = m[2].replace(/<[^>]+>/g, ' ').replace(/&amp;/g, '&').replace(/&#39;/g, "'")
                       .replace(/\s+/g, ' ').trim();
        if (text.length < 6 || text.length > 140 || SKIP_TEXT.test(text)) continue;
        if (!INCLUDE.test(text) || EXCLUDE.test(text)) continue;
        if (sent[text]) continue;
        sent[text] = Date.now();
        jobs.push('• <a href="' + m[1] + '">' + escapeHtml(text) + '</a>');
      }
      if (jobs.length) {
        var src = /linkedin/i.test(msg.getFrom()) ? '💼 <b>LinkedIn</b>' : '🎓 <b>Handshake</b>';
        send(src + ': ' + escapeHtml(msg.getSubject()) + '\n' + jobs.slice(0, 20).join('\n'));
      }
    });
    thread.addLabel(label);
  });

  // forget titles after 60 days
  var cutoff = Date.now() - 60 * 864e5;
  Object.keys(sent).forEach(function (k) { if (sent[k] < cutoff) delete sent[k]; });
  props.setProperty('sent', JSON.stringify(sent));
}

function send(text) {
  var p = PropertiesService.getScriptProperties();
  UrlFetchApp.fetch('https://api.telegram.org/bot' + p.getProperty('TELEGRAM_BOT_TOKEN') + '/sendMessage', {
    method: 'post', contentType: 'application/json', muteHttpExceptions: true,
    payload: JSON.stringify({ chat_id: p.getProperty('TELEGRAM_CHAT_ID'), text: text.slice(0, 4000),
                              parse_mode: 'HTML', disable_web_page_preview: true })
  });
}

function escapeHtml(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
