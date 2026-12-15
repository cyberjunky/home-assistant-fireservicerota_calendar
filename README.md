[![GitHub Release][releases-shield]][releases]
[![GitHub Activity][commits-shield]][commits]
[![License][license-shield]](LICENSE)
![Project Maintenance][maintenance-shield]

[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue.svg?style=for-the-badge&logo=paypal)](https://www.paypal.me/cyberjunkynl/)
[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor-GitHub-red.svg?style=for-the-badge&logo=github)](https://github.com/sponsors/cyberjunky)

# FireServiceRota Calendar

<img src="custom_components/fireservicerota_calendar/brand/icon.png" alt="FireServiceRota Calendar" width="128" align="right">

> **Unofficial.** An independent project, not affiliated with, endorsed by or sponsored by FireServiceRota or BrandweerRooster.

See and change your availability in [BrandweerRooster](https://www.brandweerrooster.nl) or [FireServiceRota](https://www.fireservicerota.co.uk) from the calendar you already use.

It works both ways with **Google Calendar, Outlook, iCloud** and other CalDAV calendars. Your availability is in your own calendar, on your phone too. Move, change or delete it there, or add an event such as **"Niet beschikbaar"** on Saturday 14:00–18:00, and BrandweerRooster changes with it. A change in BrandweerRooster shows up in your calendar.

## Features

- **Your availability as a calendar in Home Assistant:** one calendar per station, with the periods you are available, unavailable and on standby duty (kazernedienst). It works with the calendar dashboard card, automations and voice assistants.
- **Change it from Home Assistant:** add, move or delete periods in the calendar, or use the `calendar.create_event` action in an automation.
- **Both ways with your own calendar:** your availability as events in the Google, Outlook, iCloud or CalDAV calendar you choose, your main one if you like. Your own events in it are never changed or deleted.
- **No other integration needed:** it connects to your calendar service itself.
- **Safe for the station:** by default, a change that would leave the station short of people is refused, and you get a notification. You can turn this off.
- **Availability codes:** put the name of a code in the title, such as "Vakantie", and the code is set.
- **Signs in once:** your password is used to get a token and is not stored.

## How it works

```
Your phone / laptop ◄──► Google / Outlook / iCloud ◄──► Home Assistant ◄──► BrandweerRooster
```

Your phone and Home Assistant never talk to each other directly. Both talk to your calendar service. Home Assistant only makes outgoing connections, so you **don't** need to open ports or expose Home Assistant to the internet. A change in your Google or Outlook calendar is picked up within about 30 seconds, in iCloud or CalDAV within about 2 minutes, and a change in BrandweerRooster within about a minute (changes more than 14 days ahead: 5 minutes). Calendar links are read every 5 minutes.

## Installation

### HACS

1. In HACS, open the menu (⋮) → **Custom repositories**, add `https://github.com/cyberjunky/home-assistant-fireservicerota_calendar` as an **Integration**.
2. Install **FireServiceRota Calendar** and restart Home Assistant.

### Manual

Copy `custom_components/fireservicerota_calendar` to the `custom_components` folder of your Home Assistant configuration, and restart Home Assistant.

## Setup

1. **Settings → Devices & services → Add integration → FireServiceRota Calendar.**
2. Choose BrandweerRooster or FireServiceRota, and sign in with the email address and password of the app.
3. Choose where your calendar is: **Google**, **Outlook**, **iCloud**, another **CalDAV** service, a calendar **already in Home Assistant**, or **don't sync**. Each choice shows what to do, step by step; the details are below.
4. Choose the station and the settings.

You get a calendar for each station you belong to, named after the station in BrandweerRooster, such as `calendar.kazerne_noord_availability`. Under **Settings → Devices & services → FireServiceRota Calendar**, **⋮ → Reconfigure** changes the calendar, and **Configure** changes the settings.

## Your calendar

### What you can do in your calendar

| In your calendar | In BrandweerRooster |
|---|---|
| Move or resize an availability event | Your availability moves with it. You become unavailable for a part you drop from your recurring schedule. |
| Change its title to "Niet beschikbaar" or the name of a code | You are unavailable for that period, or the code is set. |
| Delete an event from your recurring schedule | You are unavailable for that period. |
| Delete a change, such as "Niet beschikbaar" | The change is removed and your recurring schedule applies again. |
| Add an event "Beschikbaar" or "Niet beschikbaar" | You are (un)available for that period. |

A change BrandweerRooster refuses, and a change to standby duty, is put back in your calendar and you get a notification. An event that overlaps standby duty changes only the time around it. If you delete all the availability events at once, they are put back too, and your availability doesn't change. The events don't remind you and don't mark you as busy. When you choose another calendar or remove the integration, the coming events are taken out again.

Your main calendar is fine: with **Other events** on **Ignore them**, the default for these calendars, your normal appointments change nothing.

### Only available, and standby duty in a calendar of its own

- **Show when I'm unavailable** (under **Configure**): switch it off to see only when you are available. No event then means unavailable: deleting an event, or making it shorter, makes you unavailable for that time, also where your recurring schedule says available. Add an event "Beschikbaar" to be available.
- **Standby duty in another calendar** (when you choose the calendar, under **⋮ → Reconfigure**): standby duty goes to a calendar of its own, so you can give it a colour of its own, such as blue for "op blauw staan". Make the calendar in your calendar app first. Events you add to it change nothing, and standby duty you move or delete there is put back. A calendar service can't make a calendar of your own read only, so it can still be moved on your phone for a few minutes.

### Set up your calendar

<details>
<summary><b>Google Calendar</b></summary>

Google lets an app write to your calendar only with an OAuth client of your own. You create it once; it is free.

Before you sign in, open [my.home-assistant.io](https://my.home-assistant.io) in the same browser and check that it has the address of the Home Assistant you are setting up. The sign-in comes back through it.

1. [Enable the Google Calendar API](https://console.cloud.google.com/apis/library/calendar-json.googleapis.com). Create a project if Google asks for one.
2. Set up the [consent screen](https://console.cloud.google.com/auth/overview):
   - **Google Workspace:** choose audience **Internal**.
   - **Personal account:** choose **External**, then **Publish app**. Without publishing, Google ends the sign-in after 7 days. Google warns that the app is not verified; that is your own app, so choose **Advanced** and continue.
3. [Create a client](https://console.cloud.google.com/auth/clients) of type **Web application**. Under **Authorized redirect URIs** add the address the setup shows, normally `https://my.home-assistant.io/redirect/oauth`.
4. Enter the client ID and the client secret in the setup, and sign in. Leave all permissions ticked.
5. Choose the calendar.

</details>

<details>
<summary><b>Outlook (Outlook.com, Microsoft 365)</b></summary>

Microsoft lets an app write to your calendar only with an app registration of your own. You create it once; it is free.

Before you sign in, open [my.home-assistant.io](https://my.home-assistant.io) in the same browser and check that it has the address of the Home Assistant you are setting up. The sign-in comes back through it.

1. Open the [app registrations](https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade) and choose **New registration**. With a personal Outlook.com account you first need a free Azure account.
2. Under **Supported account types** choose accounts in any organizational directory **and personal Microsoft accounts**.
3. Under **Redirect URI** choose **Web** and enter the address the setup shows, normally `https://my.home-assistant.io/redirect/oauth`.
4. Copy the **Application (client) ID**. Under **Certificates & secrets** make a **New client secret** and copy its **Value**.
5. Enter both in the setup, sign in, and choose the calendar. On Microsoft 365 your admin may have to approve the app.

The secret expires after at most 24 months. Home Assistant then asks you to sign in again, with a new one.

</details>

<details>
<summary><b>iCloud (iPhone, iPad, Mac)</b></summary>

The integration uses your iCloud calendars with CalDAV, using an app-specific password, never your own password.

1. Go to [account.apple.com](https://account.apple.com), then **Sign-In and Security → App-Specific Passwords**, and create one, for example "Home Assistant".
2. Enter your Apple Account and that password in the setup.
3. Choose the calendar from the list of your iCloud calendars.

</details>

<details>
<summary><b>Other CalDAV services (Nextcloud, Fastmail and others)</b></summary>

Enter the CalDAV address your service gives for your account, with your user name and password, and choose the calendar. Some services want an app password.

</details>

### Read only

These work one way: events you add change your availability, but your availability is not shown in the calendar. It's best to create a separate calendar for the changes, for example "BWR Beschikbaarheid", or to set **Other events** to **Ignore them**. Otherwise every event in the calendar changes your availability.

<details>
<summary><b>Google Calendar link</b></summary>

Without signing in to Google: your events change your availability, but your availability is not shown in your calendar. Google gives every calendar a private link in iCal format, which the integration reads.

1. Open the [Google Calendar settings](https://calendar.google.com/calendar/r/settings).
2. Under **Settings for my calendars**, click the calendar.
3. Under **Integrate calendar**, copy the **Secret address in iCal format**.
4. Paste it in the setup.

Keep this link secret: anyone who has it can read the calendar. If it leaks, use **Reset** next to it in Google and enter the new link under Reconfigure.

Use the **secret** address, which ends in `/private-…/basic.ics`, not the public address above it, which ends in `/public/basic.ics`. The calendar doesn't need to be public.

**Google Workspace** (a work or organisation account): the secret address is missing when the admin limits sharing outside the organisation to free/busy information. The admin can change this in the [Admin console](https://admin.google.com) under **Apps → Google Workspace → Calendar → Sharing settings**: set the external sharing option, for secondary calendars and if needed for primary calendars, to at least **Share all information, but outsiders cannot change calendars**. It can take up to a day before the secret address appears. Or use a personal Google account.

</details>

<details>
<summary><b>Outlook calendar link</b></summary>

Without signing in to Microsoft. Outlook can publish a calendar as an ICS link, which the integration reads.

1. Open Outlook on the web, then **Settings → Calendar → Shared calendars**.
2. Under **Publish a calendar**, choose the calendar and **Can view all details**, then **Publish**.
3. Copy the **ICS** link and paste it in the setup.

Outlook updates a published calendar with a delay, sometimes of hours. Keep the link secret: anyone who has it can read the calendar.

</details>

<details>
<summary><b>A calendar already in Home Assistant</b></summary>

Any calendar entity works, for example one from the CalDAV, Google Calendar, Remote Calendar or [Local Calendar](https://www.home-assistant.io/integrations/local_calendar/) integration. A Local Calendar is handy to try the sync without an external calendar.

</details>

### Settings

| Setting | What it does |
|---|---|
| Put my availability in this calendar | For iCloud and CalDAV: on for both ways, off to only read your events. Off if you set it up before version 0.3.0. |
| Show when I'm unavailable | On by default. Off: only the periods you are available are in your calendar. Google, Outlook, iCloud and CalDAV. |
| Station | The station whose availability the events change, if you belong to more than one. |
| Days ahead | How far ahead events are synced (default 60). Events further ahead are synced when they come closer. |
| Other events | What an event like "Tandarts" means, whose title doesn't say whether you are available: ignore it (default for Google, Outlook, iCloud and CalDAV), make you unavailable (default for the read-only choices) or make you available. |
| Save changes that leave the station short | Off by default: BrandweerRooster then refuses such a change and you get a notification. |

### Event titles

| Title | Result |
|---|---|
| `Niet beschikbaar`, `Unavailable` | Unavailable |
| `Beschikbaar`, `Available` | Available |
| The name of an availability code, such as `Vakantie` | That code. Available or unavailable as the code says, unless the title also says it. |
| Anything else, such as `Tandarts` | What you chose for **Other events** |

The event's description becomes the comment in BrandweerRooster. Without a description, a title such as "Tandarts" is used as the comment. All-day events cover whole days. A repeating event is synced as separate periods.

### What happens when

For events you add yourself:

- **New event:** you are made (un)available for its period, at the next sync. When the event has already started, only the remaining part is sent.
- **Moved or changed event:** the old period is cleared and the new one is sent.
- **Deleted event:** the period is cleared, so your recurring schedule applies again. With **Show when I'm unavailable** off, deleting a "Beschikbaar" event makes you unavailable instead.
- **Refused event:** you get a notification with the reason. It isn't sent again until you change or delete the event.

## Limitations

- **Delay:** your phone first has to send a change to your calendar service, and then the sync has to pick it up. Calendar links are read every 5 minutes, and Outlook can take longer to update a published calendar. This is meant for planning ahead, not for "I'm leaving now".
- **Standby duty** (kazernedienst) can't be changed: that goes through a duty exchange in BrandweerRooster. An event over standby duty, such as "Vakantie", changes only the time around it; one that is only standby duty is refused.
- **Clearing is by period:** deleting an event clears *every* change in that period, including one you made in the BrandweerRooster app. Changes from other events that overlap are sent again.
- **Changes in the BrandweerRooster calendar in Home Assistant:** your recurring schedule itself never changes. Deleting one of its blocks makes you unavailable for that period, and shortening or moving a block makes you unavailable for the part you dropped. A block longer than a day is not removed in one go: add a "Niet beschikbaar" event instead. Repeating events can't be added there.
- **Both ways:** your availability is in your calendar for the number of days ahead you chose. Events you move beyond that disappear from your calendar until they come closer, but the change is made.
- When you switch off the sync, the changes it made stay in BrandweerRooster.

## Troubleshooting

<details>
<summary><b>"Invalid state. Is My Home Assistant configured to go to the right instance?"</b></summary>

After signing in to Google or Microsoft you came back at another Home Assistant, or Home Assistant was restarted in the meantime.

1. Open [my.home-assistant.io](https://my.home-assistant.io) in the same browser, and set the address you use for this Home Assistant, with `http://` or `https://` and the port.
2. Close the sign-in page and start the setup or **⋮ → Reconfigure** again. The client ID and secret stay the same.

</details>

<details>
<summary><b>A change on my phone doesn't reach BrandweerRooster</b></summary>

First look in the **online** calendar, such as [calendar.google.com](https://calendar.google.com).

**The change isn't there:** your phone hasn't sent it yet. For Google Calendar on Android:

1. In the Google Calendar app, open **☰ → Settings**, tap the calendar and turn on **Sync**.
2. In the Android settings, open your account → **Account sync**, turn on **Calendar** and choose **Sync now**.
3. Check that the event is in the account and the calendar you chose in the setup.
4. Turn off Battery Saver and Data Saver, and allow background data for the app.

Until this works, don't change the same event online as well: the late change from your phone can overwrite it.

**The change is there:** wait a few minutes. Then look for a notification in Home Assistant, and at `last_error` under `sync` in the [diagnostics](#diagnostics).

</details>

<details>
<summary><b>An event jumps back after I change it</b></summary>

BrandweerRooster refused the change, or it was standby duty. The notification in Home Assistant has the reason.

</details>

## Diagnostics

**Settings → Devices & services → FireServiceRota Calendar → ⋮ → Download diagnostics** shows your stations, the coming schedule and the state of the sync, without your tokens, email address or comments.

### Debug logging

```yaml
logger:
  logs:
    custom_components.fireservicerota_calendar: debug
    aiofireservicerota: debug
```

## Development

```bash
uv venv -p 3.14 .venv
uv pip install -p .venv/bin/python -r requirements_lint.txt -r requirements.txt
.venv/bin/pytest
./scripts/lint
```

The tests mock the FireServiceRota API and need no account.

## 💖 Support This Project

If you find this integration useful, please consider supporting its continued development:

[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue.svg?style=for-the-badge&logo=paypal)](https://www.paypal.me/cyberjunkynl/)
[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor-GitHub-red.svg?style=for-the-badge&logo=github)](https://github.com/sponsors/cyberjunky)

## License

MIT, see [LICENSE](LICENSE).

---

[releases-shield]: https://img.shields.io/github/release/cyberjunky/home-assistant-fireservicerota_calendar.svg?style=for-the-badge
[releases]: https://github.com/cyberjunky/home-assistant-fireservicerota_calendar/releases
[commits-shield]: https://img.shields.io/github/commit-activity/y/cyberjunky/home-assistant-fireservicerota_calendar.svg?style=for-the-badge
[commits]: https://github.com/cyberjunky/home-assistant-fireservicerota_calendar/commits/main
[license-shield]: https://img.shields.io/github/license/cyberjunky/home-assistant-fireservicerota_calendar.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/badge/maintainer-cyberjunky-blue.svg?style=for-the-badge
