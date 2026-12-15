# Data Card

## Contents

- 3,000 tasks total, split evenly across product purchasing, service booking, and talent screening.
- Four provider candidates per task, totaling 12,000 task-candidate entries.
- Five selectable entities per task, totaling 15,000 entity records.
- Per domain, the development, validation, and test partitions contain 250, 250, and 500 tasks.

## Sources and transformations

Product requirements are derived from WebShop human-inspection attributes. The released listings are controlled synthetic WebMall adaptations, not live merchant offers. The raw WebShop item snapshot is excluded. Service inventory and booking options are synthetic. Talent role skills use O*NET occupation and skill references, while candidate profiles are synthetic skill work samples.

## Talent privacy

Talent tasks use anonymous candidate IDs. Profiles contain only templated skill descriptions. They do not contain real-person names, contact details, or links to personal profiles. The talent set has 1,000 screening tasks and 5,000 candidate profile records.

## Labels and intended use

Private evaluator labels are not included. The public task and detail files are intended for agent input and environment interaction. Do not treat synthetic inventory or candidate profiles as real commercial or employment data.

## Partitions

Product source items and talent occupation groups are separated across partitions. The benchmark manifest records the released partition and source metadata.
