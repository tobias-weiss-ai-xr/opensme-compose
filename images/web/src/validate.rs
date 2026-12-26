//! Contact-form validation + inquiry document shape.
//! Honeypot: a hidden `company` field — bots fill it, humans don't.

/// The form fields as submitted (already HTML-unescaped by axum's
/// form extractor; this module only validates + shapes them).
#[derive(Debug, Clone)]
pub struct ContactInput {
    pub name: String,
    pub email: String,
    pub phone: String,
    pub message: String,
    /// true when the honeypot tripped — respond 200 but do NOT persist
    pub spam: bool,
}

pub const MAX_MESSAGE_LEN: usize = 5000;
pub const MAX_NAME_LEN: usize = 120;

/// Minimal email sanity: one @, non-empty local + domain, no whitespace.
pub fn plausible_email(s: &str) -> bool {
    let s = s.trim();
    if s.len() < 6 || s.len() > 254 || s.contains(char::is_whitespace) {
        return false;
    }
    match s.split_once('@') {
        Some((local, domain)) => {
            !local.is_empty() && domain.contains('.') && !domain.starts_with('.') && !domain.ends_with('.')
        }
        None => false,
    }
}

pub fn validate(name: &str, email: &str, phone: &str, message: &str, company: &str) -> Result<ContactInput, String> {
    // Honeypot: pretend success, persist nothing.
    if !company.trim().is_empty() {
        return Ok(ContactInput {
            name: String::new(),
            email: String::new(),
            phone: String::new(),
            message: String::new(),
            spam: true,
        });
    }
    let name = name.trim().to_string();
    let email = email.trim().to_string();
    let phone = phone.trim().to_string();
    let message = message.trim().to_string();

    if name.is_empty() || name.len() > MAX_NAME_LEN {
        return Err("Bitte geben Sie Ihren Namen an.".into());
    }
    if !plausible_email(&email) {
        return Err("Bitte geben Sie eine gültige E-Mail-Adresse an.".into());
    }
    if message.is_empty() || message.len() > MAX_MESSAGE_LEN {
        return Err("Bitte schreiben Sie eine Nachricht (max. 5000 Zeichen).".into());
    }
    if phone.len() > 40 {
        return Err("Telefonnummer zu lang.".into());
    }
    Ok(ContactInput { name, email, phone, message, spam: false })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_valid_contact() {
        let c = validate("Max Muster", "max@example.de", "+49 123", "Hallo, ich interessiere mich.", "").unwrap();
        assert!(!c.spam);
        assert_eq!(c.name, "Max Muster");
    }

    #[test]
    fn rejects_bad_email() {
        assert!(validate("Max", "kein-email", "", "hi", "").is_err());
        assert!(validate("Max", "a@b", "", "hi", "").is_err());
        assert!(validate("Max", "a b@c.de", "", "hi", "").is_err());
    }

    #[test]
    fn rejects_empty_name_and_message() {
        assert!(validate("", "a@b.de", "", "hi", "").is_err());
        assert!(validate("Max", "a@b.de", "", "   ", "").is_err());
    }

    #[test]
    fn honeypot_swallows_but_reports_spam() {
        let c = validate("Bot", "bot@spam.io", "", "buy now", "Bot Inc").unwrap();
        assert!(c.spam);
        assert!(c.name.is_empty());
    }

    #[test]
    fn trims_inputs() {
        let c = validate("  Max  ", " a@b.de ", "", " hi ", "").unwrap();
        assert_eq!(c.email, "a@b.de");
        assert_eq!(c.message, "hi");
    }
}
