/**
 * Google Apps Script Web App for WhatsApp Second Brain `!remind me` commands.
 *
 * Creates BOTH:
 *   1. A timed Google Calendar event with a popup/push alarm at the exact target time.
 *   2. A checkable Google Task on the target due date (with the time in the title).
 *
 * One-time Setup (2 minutes, never expires):
 *   1. Go to https://script.google.com -> New project -> paste this file as Code.gs.
 *   2. In the left sidebar, click Services (+) -> add "Tasks API" (identifier: Tasks).
 *   3. Go to Project Settings (gear icon) -> Script Properties -> Add property:
 *        Key:   REMINDER_SECRET
 *        Value: <same random secret you put in GOOGLE_REMINDER_SECRET in .env>
 *   4. Click Deploy -> New deployment -> Web app:
 *        Execute as: Me
 *        Who has access: Anyone (protected by REMINDER_SECRET)
 *   5. Copy the Web app URL into GOOGLE_REMINDER_WEBHOOK_URL in your .env file.
 */

function doPost(e) {
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : '{}';
    const data = JSON.parse(raw);

    const expectedSecret = PropertiesService.getScriptProperties().getProperty('REMINDER_SECRET') || '';
    if (!expectedSecret || data.secret !== expectedSecret) {
      return jsonResponse_({ ok: false, error: 'Unauthorized: secret mismatch' });
    }

    const title = String(data.title || 'WhatsApp Reminder').trim();
    const dueDate = String(data.due_date || '').trim();
    const dueTime = String(data.due_time || '09:00').trim();
    const startIso = String(data.start_iso || '').trim();
    const endIso = String(data.end_iso || '').trim();
    const alertMinutes = Math.max(0, Number(data.alert_minutes_before || 0));
    const notes = String(data.notes || 'Created from WhatsApp Second Brain').trim();

    const result = {
      ok: false,
      calendar_created: false,
      task_created: false,
      calendar_error: '',
      task_error: '',
    };

    // 1. Create timed Google Calendar event with popup/push alarm
    try {
      const startDt = new Date(startIso);
      const endDt = endIso ? new Date(endIso) : new Date(startDt.getTime() + 15 * 60 * 1000);
      const cal = CalendarApp.getDefaultCalendar();
      const event = cal.createEvent('⏰ ' + title, startDt, endDt, {
        description: notes + '\n\nLogged via WhatsApp Second Brain (!remind me)',
      });
      event.removeAllReminders();
      event.addPopupReminder(alertMinutes);
      result.calendar_created = true;
      result.calendar_event_id = event.getId();
    } catch (calErr) {
      result.calendar_error = String(calErr);
    }

    // 2. Create Google Task on the target due date (Tasks API v1 is date-only, so time is included in title)
    try {
      if (typeof Tasks === 'undefined' || !Tasks.Tasks) {
        throw new Error('Enable the "Tasks API" under Services (+) in Apps Script');
      }
      const taskBody = {
        title: dueTime + ' — ' + title,
        notes: notes,
      };
      if (dueDate) {
        taskBody.due = dueDate + 'T00:00:00.000Z';
      }
      const createdTask = Tasks.Tasks.insert(taskBody, '@default');
      result.task_created = true;
      result.task_id = createdTask.id;
    } catch (taskErr) {
      result.task_error = String(taskErr);
    }

    result.ok = result.calendar_created || result.task_created;
    return jsonResponse_(result);
  } catch (err) {
    return jsonResponse_({ ok: false, error: String(err) });
  }
}

function jsonResponse_(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
