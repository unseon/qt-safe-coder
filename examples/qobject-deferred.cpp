#include <QObject>

int main()
{
    auto* object = new QObject();
    object->deleteLater();
    return 0;
}
