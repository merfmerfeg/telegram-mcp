# Project Scope

Telegram Knowledge Grabber is a source for a shared knowledge base about building AI agents. LifeLog can contribute to the same knowledge base independently.

## Agreed Workflow

1. Each morning, a Telegram client reads the available posts and comments in the selected channels. It uses the client API to access discussion threads. [Telegram documentation on discussion threads](https://core.telegram.org/api/discussion)
2. Each run resumes where the last successful sync left off for each source. It picks up new comments on older posts and catches up after a missed run.
3. The project identifies candidate notes on agent setup, troubleshooting, and tooling. Each candidate records the takeaway, when it applies, whether it has been verified, and links to the post and key replies. If the knowledge base already covers the takeaway, the project proposes an update to the existing note.

## First Prototype

Use synthetic threads to verify that a late comment is picked up and that rereading a thread after a failure keeps one copy of each message. Then check coverage for one or two authorized sources. The client library, the amount of history to load, and the knowledge base import format remain open.

## Conditions for Using Sources

Before connecting a live source, verify that the proposed collection, storage, and processing are permitted. Telegram restricts access to user-generated content and prohibits collecting it or using it to develop, enhance, or deploy AI. Its terms provide for limited exceptions when all affected users individually give explicit consent for the specific content and context. [Telegram's content licensing terms](https://telegram.org/tos/content-licensing) · [Telegram API terms](https://core.telegram.org/api/terms)

Client access establishes that a channel can be read. The first prototype uses synthetic data.
