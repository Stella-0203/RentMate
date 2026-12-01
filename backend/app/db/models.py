"""Import ORM models so they share one metadata registry."""


def import_all_models() -> None:
    from app.modules.agent import models as agent_models
    from app.modules.archive import models as archive_models
    from app.modules.identity import models as identity_models
    from app.modules.planning import models as planning_models
    from app.modules.property import models as property_models
    from app.modules.viewing import models as viewing_models

    _ = (
        agent_models,
        archive_models,
        identity_models,
        planning_models,
        property_models,
        viewing_models,
    )
