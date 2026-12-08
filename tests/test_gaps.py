"""Skill-gap report over saved postings (offline, deterministic)."""
from tailor.gaps import posting_terms, skill_gaps
from tailor.models import Profile
from tailor.profile import assign_ids

PROFILE = assign_ids(Profile.model_validate({
    "name": "Ana Putri", "location": "Jakarta, Indonesia",
    "skills": ["React.js", "REST APIs", "CSS"],
    "experience": [{"organization": "Acme", "title": "Frontend Developer",
                    "bullets": [{"text": "Containerised the storefront with Docker"}]}],
    "education": [{"institution": "Universitas Indonesia", "degree": "BSc Information Technology"}],
}))


def posting(company: str, location: str, text: str) -> dict:
    return {"url": f"https://jobs.example.com/{company}", "title": "Frontend Developer", "company": company,
            "location": location, "text": text}


POSTINGS = [
    posting("Nimbus Labs", "Jakarta, Indonesia",
            "Nimbus Labs\nWe build with React and Next.js. You will work with Docker and RESTful APIs in Jakarta.\n"
            "Requirements: Bachelor's degree in Computer Science or Information Technology."),
    posting("Orbit Labs", "Bandung, Indonesia",
            "Orbit Labs\nOur stack uses NextJS, React and Docker daily with CI/CD. Build RESTful APIs for Jakarta.\n"
            "- Bachelor degree in Computer Science or Information Technology."),
    posting("Kite", "Remote",
            "Join Kite to ship Next.js apps with React. Experience with Kafka is a plus. We run CI/CD with Docker."),
]


def test_posting_terms_skip_sentence_starts_and_trim_common_words():
    terms = posting_terms("Strong React skills.\n- Docker experience, plus Next.js and CI/CD.\n"
                          "Pendidikan minimal S1 Teknik Informatika.")
    assert {k: v[0] for k, v in terms.items()} == {
        "react": "React", "next": "Next.js", "cicd": "CI/CD", "teknikinformatika": "Teknik Informatika",
    }
    assert terms["teknikinformatika"][2] is True  # read as a field of study
    assert terms["react"][2] is False


def test_skill_gaps_against_profile():
    report = skill_gaps(PROFILE, POSTINGS)

    assert (report.postings, report.companies) == (3, 3)
    # React / RESTful APIs are covered by listed skills, Kafka is asked by one company only, Jakarta is a place,
    # and 'Labs' only ever appears in the posting company's own name
    assert [(g.term, g.companies, g.status) for g in report.gaps] == [
        ("Docker", 3, "unlisted"),  # in a bullet, not a listed skill
        ("Next.js", 3, "missing"),  # 'NextJS' spelling merged
        ("CI/CD", 2, "missing"),
    ]
    assert [(g.term, g.companies, g.status) for g in report.degrees] == [
        ("Computer Science", 2, "other"), ("Information Technology", 2, "yours"),
    ]
    strengths = dict(report.strengths)
    assert strengths["React.js"] == 3
    assert strengths["REST APIs"] == 2  # 'RESTful APIs' counts
