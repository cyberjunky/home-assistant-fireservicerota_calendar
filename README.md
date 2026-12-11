[![GitHub Release][releases-shield]][releases]
[![GitHub Activity][commits-shield]][commits]
[![License][license-shield]](LICENSE)
![Project Maintenance][maintenance-shield]

[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue.svg?style=for-the-badge&logo=paypal)](https://www.paypal.me/cyberjunkynl/)
[![Sponsor on GitHub](https://img.shields.io/badge/Sponsor-GitHub-red.svg?style=for-the-badge&logo=github)](https://github.com/sponsors/cyberjunky)

# FireServiceRota Calendar

<img src="custom_components/fireservicerota_calendar/brand/icon.png" alt="FireServiceRota Calendar" width="128" align="right">

> **Unofficial.** An independent project, not affiliated with, endorsed by or sponsored by FireServiceRota or BrandweerRooster.

Change your availability in [BrandweerRooster](https://www.brandweerrooster.nl) or [FireServiceRota](https://www.fireservicerota.co.uk) from the calendar you already use: iCloud, Google or Outlook.

BrandweerRooster's calendar subscription is read-only. You can see your schedule on your phone, but to change it you have to open the BrandweerRooster app or website. With this integration you add an event such as **"Niet beschikbaar"** on Saturday 14:00–18:00 to a calendar of your own. Home Assistant reads it and makes you unavailable for that period. When you move or delete the event, the change is undone.

## Features

- **Your availability as a calendar in Home Assistant:** one calendar per station, with the periods you are available, unavailable and on standby duty (kazernedienst). It works with the calendar dashboard card, automations and voice assistants.
- **Change it from Home Assistant:** add, move or delete periods in the calendar, or use the `calendar.create_event` action in an automation.
- **Sync from your own calendar:** events in a Google, Outlook or iCloud calendar change your availability. The integration connects to them itself, so you need no other integration and no Google Cloud or Azure setup.
- **Safe for the station:** by default, a change that would leave the station short of people is refused, and you get a notification. You can turn this off.
- **Availability codes:** put the name of a code in the title, such as "Vakantie", and the code is set.
- **Signs in once:** your password is used to get a token and is not stored.

## How it works

```
Your phone / laptop ──sync──► iCloud / Google / Outlook ◄──reads── Home Assistant ──► BrandweerRooster
     (as usual)                  (stores the calendar)              (every 5 minutes)
```

Your phone and Home Assistant never talk to each other directly. Both talk to your calendar service: the integration reads Google, Outlook and iCloud itself. Home Assistant only makes outgoing connections, so you **don't** need to open ports, set up a proxy or a certificate, or expose Home Assistant to the internet.

You keep the BrandweerRooster calendar subscription you already have, to see the result. It's best to use a separate calendar for the changes, for example "BWR Beschikbaarheid", and not your main calendar: every event in it changes your availability.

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

You get a calendar for each station you belong to, named after the station in BrandweerRooster, such as `calendar.kazerne_noord_availability`. To change the calendar or the settings later: **Settings → Devices & services → FireServiceRota Calendar → Configure**.

## Your calendar

First create a separate calendar for the changes, for example "BWR Beschikbaarheid", in the calendar app you use. Every event in it changes your availability, so don't use your main calendar.

<details>
<summary><b>Google Calendar (Android, web)</b></summary>

Google gives every calendar a private link in iCal format, which the integration reads.

1. Open the [Google Calendar settings](https://calendar.google.com/calendar/r/settings).
2. Under **Settings for my calendars**, click the calendar.
3. Under **Integrate calendar**, copy the **Secret address in iCal format**.
4. Paste it in the setup.

Keep this link secret: anyone who has it can read the calendar. If it leaks, use **Reset** next to it in Google and enter the new link under Configure.

Use the **secret** address, which ends in `/private-…/basic.ics`, not the public address above it, which ends in `/public/basic.ics`. The calendar doesn't need to be public.

**Google Workspace** (a work or organisation account): the secret address is missing when the admin limits sharing outside the organisation to free/busy information. The admin can change this in the [Admin console](https://admin.google.com) under **Apps → Google Workspace → Calendar → Sharing settings**: set the external sharing option, for secondary calendars and if needed for primary calendars, to at least **Share all information, but outsiders cannot change calendars**. It can take up to a day before the secret address appears. Or use a personal Google account.

</details>

<details>
<summary><b>Outlook (Outlook.com, Microsoft 365)</b></summary>

Outlook can publish a calendar as an ICS link, which the integration reads.

1. Open Outlook on the web, then **Settings → Calendar → Shared calendars**.
2. Under **Publish a calendar**, choose the calendar and **Can view all details**, then **Publish**.
3. Copy the **ICS** link and paste it in the setup.

Outlook updates a published calendar with a delay, sometimes of hours. Keep the link secret: anyone who has it can read the calendar.

</details>

<details>
<summary><b>iCloud (iPhone, iPad, Mac)</b></summary>

The integration reads your iCloud calendars with CalDAV, using an app-specific password, never your own password.

1. Go to [account.apple.com](https://account.apple.com), then **Sign-In and Security → App-Specific Passwords**, and create one, for example "Home Assistant".
2. Enter your Apple Account and that password in the setup.
3. Choose the calendar from the list of your iCloud calendars.

</details>

<details>
<summary><b>Other CalDAV services (Nextcloud, Fastmail and others)</b></summary>

Enter the CalDAV address your service gives for your account, with your user name and password, and choose the calendar. Some services want an app password.

</details>

<details>
<summary><b>A calendar already in Home Assistant</b></summary>

Any calendar entity works, for example one from the CalDAV, Google Calendar, Remote Calendar or [Local Calendar](https://www.home-assistant.io/integrations/local_calendar/) integration. A Local Calendar is handy to try the sync without an external calendar.

</details>

### Settings

| Setting | What it does |
|---|---|
| Station | The station whose availability the events change, if you belong to more than one. |
| Days ahead | How far ahead events are synced (default 60). Events further ahead are synced when they come closer. |
| Events with neither word in the title make you | Unavailable (default) or available: what an event like "Tandarts" means. |
| Save changes that leave the station short | Off by default: BrandweerRooster then refuses such a change and you get a notification. |

### Event titles

| Title | Result |
|---|---|
| `Niet beschikbaar`, `Unavailable` | Unavailable |
| `Beschikbaar`, `Available` | Available |
| The name of an availability code, such as `Vakantie` | That code. Available or unavailable as the code says, unless the title also says it. |
| Anything else, such as `Tandarts` | The default from the options |

The event's description becomes the comment in BrandweerRooster. Without a description, a title such as "Tandarts" is used as the comment. All-day events cover whole days. A repeating event is synced as separate periods.

### What happens when

- **New event:** you are made (un)available for its period, within about 5 minutes. When the event has already started, only the remaining part is sent.
- **Moved or changed event:** the old period is cleared and the new one is sent.
- **Deleted event:** the period is cleared, so your recurring schedule applies again.
- **Refused event:** you get a notification with the reason. It isn't sent again until you change or delete the event.

## Limitations

- **Delay:** the sync reads your calendar every 5 minutes; Outlook can take longer to update a published calendar. Your phone then has to refresh the BrandweerRooster subscription. This is meant for planning ahead, not for "I'm leaving now".
- **Standby duty** (kazernedienst) can't be changed: that goes through a duty exchange in BrandweerRooster.
- **Clearing is by period:** deleting an event clears *every* change in that period, including one you made in the BrandweerRooster app. Changes from other events that overlap are sent again.
- **Changes in the BrandweerRooster calendar in Home Assistant:** only periods you set yourself can be moved or deleted, not the recurring schedule. Repeating events can't be added there.
- When you switch off the sync, the changes it made stay in BrandweerRooster.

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
