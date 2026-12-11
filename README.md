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
- **Sync from your own calendar:** events in an iCloud, Google, Outlook or other calendar in Home Assistant change your availability.
- **Safe for the station:** by default, a change that would leave the station short of people is refused, and you get a notification. You can turn this off.
- **Availability codes:** put the name of a code in the title, such as "Vakantie", and the code is set.
- **Signs in once:** your password is used to get a token and is not stored.

## How it works

```
Your phone / laptop ──sync──► iCloud / Google / Outlook ◄──reads── Home Assistant ──► BrandweerRooster
     (as usual)                  (stores the calendar)              (every 5 minutes)
```

Your phone and Home Assistant never talk to each other directly. Both talk to your calendar service. Home Assistant only makes outgoing connections, so you **don't** need to open ports, set up a proxy or a certificate, or expose Home Assistant to the internet.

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
3. Choose the calendar to sync from. The step lists the calendars Home Assistant has. If yours isn't there yet, leave it empty, add your calendar as described below, and choose it later under **Configure**.

You get a calendar for each station you belong to, named after the station in BrandweerRooster, such as `calendar.kazerne_noord_availability`.

## Syncing from your own calendar

First add your own calendar to Home Assistant, then select it when you set up this integration, or later under **Configure**.

### Step 1: add your calendar to Home Assistant

<details>
<summary><b>iCloud (iPhone, iPad, Mac)</b></summary>

1. In the Calendar app, create a new iCloud calendar, for example "BWR Beschikbaarheid".
2. Go to [account.apple.com](https://account.apple.com) → **Sign-In and Security → App-Specific Passwords** and create a password for Home Assistant.
3. In Home Assistant, add the [CalDAV](https://www.home-assistant.io/integrations/caldav/) integration:
   - URL: `https://caldav.icloud.com`
   - Username: your Apple Account email address
   - Password: the app-specific password
4. Home Assistant now has a calendar entity for each of your iCloud calendars, such as `calendar.bwr_beschikbaarheid`.

</details>

<details>
<summary><b>Google Calendar (Android, web)</b></summary>

1. In Google Calendar, create a new calendar, for example "BWR Beschikbaarheid".
2. In Home Assistant, add the [Google Calendar](https://www.home-assistant.io/integrations/google/) integration. Its documentation explains how to create the Google credentials it needs.
3. Home Assistant now has a calendar entity for each of your Google calendars.

</details>

<details>
<summary><b>Outlook (Microsoft 365, Outlook.com)</b></summary>

Home Assistant itself has no Outlook integration. There are two options:

- **Remote Calendar (simplest).** In Outlook on the web, go to **Settings → Calendar → Shared calendars → Publish a calendar**, choose the calendar and **Can view all details**, and copy the **ICS** link. In Home Assistant, add the [Remote Calendar](https://www.home-assistant.io/integrations/remote_calendar/) integration with that link. Outlook updates a published calendar with a delay, so changes can take a while to reach Home Assistant. Anyone with the link can read the calendar, so keep it private.
- **MS365 Calendar (faster).** Install the [MS365 Calendar](https://github.com/RogerSelwyn/MS365-Calendar) custom integration from HACS. It reads your calendar through Microsoft Graph, but needs an app registration in Microsoft Entra, as its documentation explains.

</details>

Any other calendar in Home Assistant works too, such as Nextcloud or Fastmail through CalDAV, or a [Local Calendar](https://www.home-assistant.io/integrations/local_calendar/).

### Step 2: select it

In the last step of the setup, or later under **Settings → Devices & services → FireServiceRota Calendar → Configure**:

| Option | What it does |
|---|---|
| Calendar to sync from | Your own calendar from step 1. Leave it empty to sync nothing. |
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

- **Delay:** the sync runs every 5 minutes, and the CalDAV and Google integrations check your calendar every 15 minutes or so. Your phone then has to refresh the BrandweerRooster subscription. This is meant for planning ahead, not for "I'm leaving now".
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
