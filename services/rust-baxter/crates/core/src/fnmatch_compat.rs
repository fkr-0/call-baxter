#[derive(Clone, Debug)]
enum Token {
    Literal(char),
    Any,
    Star,
    Class(CharClass),
}

#[derive(Clone, Debug)]
struct CharClass {
    negated: bool,
    singles: Vec<char>,
    ranges: Vec<(char, char)>,
}

impl CharClass {
    fn matches(&self, value: char) -> bool {
        let contained = self.singles.contains(&value)
            || self
                .ranges
                .iter()
                .any(|(start, end)| *start <= value && value <= *end);
        if self.negated { !contained } else { contained }
    }
}

/// Match with the shell-style semantics used by Python `fnmatch.fnmatch` on POSIX.
///
/// Unlike path-oriented globbers, `*` and `?` match dots and `/`. Bracket classes support normal
/// positive/negated sets and ranges. Backslash is an ordinary character; there is no quoting syntax.
pub fn python_fnmatch(value: &str, pattern: &str) -> bool {
    let tokens = tokenize(pattern);
    let text: Vec<char> = value.chars().collect();
    let mut memo = vec![vec![None; text.len() + 1]; tokens.len() + 1];
    matches_from(&tokens, &text, 0, 0, &mut memo)
}

fn matches_from(
    tokens: &[Token],
    text: &[char],
    token_index: usize,
    text_index: usize,
    memo: &mut [Vec<Option<bool>>],
) -> bool {
    if let Some(cached) = memo[token_index][text_index] {
        return cached;
    }

    let matched = if token_index == tokens.len() {
        text_index == text.len()
    } else {
        match &tokens[token_index] {
            Token::Literal(expected) => {
                text.get(text_index) == Some(expected)
                    && matches_from(tokens, text, token_index + 1, text_index + 1, memo)
            }
            Token::Any => {
                text_index < text.len()
                    && matches_from(tokens, text, token_index + 1, text_index + 1, memo)
            }
            Token::Class(class) => {
                text.get(text_index)
                    .is_some_and(|value| class.matches(*value))
                    && matches_from(tokens, text, token_index + 1, text_index + 1, memo)
            }
            Token::Star => {
                matches_from(tokens, text, token_index + 1, text_index, memo)
                    || (text_index < text.len()
                        && matches_from(tokens, text, token_index, text_index + 1, memo))
            }
        }
    };
    memo[token_index][text_index] = Some(matched);
    matched
}

fn tokenize(pattern: &str) -> Vec<Token> {
    let chars: Vec<char> = pattern.chars().collect();
    let mut tokens = Vec::new();
    let mut index = 0;
    while index < chars.len() {
        match chars[index] {
            '*' => {
                if !matches!(tokens.last(), Some(Token::Star)) {
                    tokens.push(Token::Star);
                }
                index += 1;
            }
            '?' => {
                tokens.push(Token::Any);
                index += 1;
            }
            '[' => {
                if let Some((class, next_index)) = parse_class(&chars, index) {
                    tokens.push(Token::Class(class));
                    index = next_index;
                } else {
                    tokens.push(Token::Literal('['));
                    index += 1;
                }
            }
            literal => {
                tokens.push(Token::Literal(literal));
                index += 1;
            }
        }
    }
    tokens
}

fn parse_class(chars: &[char], open_index: usize) -> Option<(CharClass, usize)> {
    let mut close_index = open_index + 1;
    if close_index < chars.len() && chars[close_index] == '!' {
        close_index += 1;
    }
    if close_index < chars.len() && chars[close_index] == ']' {
        close_index += 1;
    }
    while close_index < chars.len() && chars[close_index] != ']' {
        close_index += 1;
    }
    if close_index >= chars.len() {
        return None;
    }

    let mut content = chars[open_index + 1..close_index].to_vec();
    let negated = content.first() == Some(&'!');
    if negated {
        content.remove(0);
    }

    let mut singles = Vec::new();
    let mut ranges = Vec::new();
    let mut index = 0;
    while index < content.len() {
        if index + 2 < content.len() && content[index + 1] == '-' {
            let start = content[index];
            let end = content[index + 2];
            if start <= end {
                ranges.push((start, end));
            }
            index += 3;
        } else {
            singles.push(content[index]);
            index += 1;
        }
    }

    Some((
        CharClass {
            negated,
            singles,
            ranges,
        },
        close_index + 1,
    ))
}

#[cfg(test)]
mod tests {
    use super::python_fnmatch;

    #[test]
    fn python_contract_star_question_and_dotted_kinds() {
        assert!(python_fnmatch("telegram.message.created", "telegram.*"));
        assert!(python_fnmatch("telegram.message.created", "*.message.*"));
        assert!(python_fnmatch("github.issue.opened", "github.issue.?pened"));
        assert!(python_fnmatch("a.b", "a?b"));
        assert!(python_fnmatch("a/b", "a*b"));
        assert!(!python_fnmatch(
            "github.issue.closed",
            "github.issue.?pened"
        ));
    }

    #[test]
    fn python_contract_bracket_classes_and_ranges() {
        assert!(python_fnmatch(
            "github.issue.opened",
            "github.[ip]ssue.opened"
        ));
        assert!(python_fnmatch("abc", "a[b-d]c"));
        assert!(python_fnmatch("abc", "a[!d]c"));
        assert!(!python_fnmatch("adc", "a[!d]c"));
        assert!(python_fnmatch("a.c", "a[.]c"));
    }

    #[test]
    fn unmatched_open_bracket_is_literal_like_python() {
        assert!(python_fnmatch("a[b", "a[b"));
        assert!(!python_fnmatch("acb", "a[b"));
    }
}
