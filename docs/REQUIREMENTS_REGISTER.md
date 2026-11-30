# Реестр требований реализуемого этапа

| ID | Требование | Статус | Проверка |
|---|---|---|---|
| AUTH-001 | Вход и прекращение сессии | TESTED | test_shift_close_validation_and_logout |
| AUTH-002 | Создание сотрудников и роли | TESTED | test_staff_permissions_and_blocking |
| AUTH-003 | Блокировка доступа | TESTED | test_staff_permissions_and_blocking |
| POS-001 | Тестовая продажа и защита дублей | TESTED | test_sale_atomic_idempotent |
| SHIFT-001 | Открытие и закрытие смены | TESTED | test_shift_close_validation_and_logout |

TESTED означает автоматическую проверку. Пользовательская приёмка не выполнена. Реестр охватывает текущий этап, не все требования неполного исходного ТЗ.

| STOCK-001a | Проведение поштучного прихода | TESTED | test_stock_posting_atomic_and_idempotent |
| STOCK-003a | Ручное списание и журнал | TESTED | test_stock_posting_atomic_and_idempotent |
