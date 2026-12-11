# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in this integration, please report it privately by creating a [security advisory](https://github.com/cyberjunky/home-assistant-fireservicerota_calendar/security/advisories) on GitHub.

**Please do NOT open a public issue for security vulnerabilities.** This allows us to address the issue before it becomes public knowledge.

## Security Considerations

### Network Communication

This integration talks to the FireServiceRota or BrandweerRooster API over HTTPS, and reads
the calendar you sync from: a Google or Outlook calendar link, or an iCloud or other CalDAV
account, also over HTTPS. It opens no ports.

### Credential Storage

Your password is used once to obtain OAuth tokens and is not stored. The tokens are stored
in Home Assistant's configuration entries and can change your availability:

- Keep your Home Assistant configuration secure
- Do not share your Home Assistant backups without sanitizing sensitive data
- If a backup leaks, change your FireServiceRota password, which revokes the tokens

The calendar you sync from is stored there too: a Google or Outlook calendar link, which
lets anyone who has it read that calendar, or an iCloud app-specific password, which gives
access to your iCloud calendars and contacts. If a backup leaks, reset the link in Google or
stop publishing in Outlook, and revoke the app-specific password at account.apple.com.
Diagnostics leave all of these out.

### Best Practices

1. **Keep Home Assistant updated** - Security patches are released regularly
2. **Install from official sources** - Use HACS or official GitHub releases
3. **Review the code** - As an open-source project, you can audit the code before use
4. **Secure your network** - Restrict access to your Home Assistant instance
5. **Use strong authentication** - Enable Home Assistant's user authentication

## Disclosure Timeline

When a vulnerability is confirmed:

1. We will assess the severity and impact
2. A fix will be prepared for the latest version
3. A new release will be published
4. A security advisory will be published on GitHub (with credit to the reporter if desired)

Thank you for helping keep this project secure!
