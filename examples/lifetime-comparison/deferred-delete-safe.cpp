#include <QCoreApplication>
#include <QEvent>
#include <QObject>

int main(int argc, char** argv)
{
    QCoreApplication app(argc, argv);
    auto* object = new QObject;
    object->deleteLater();
    object->parent();
    QCoreApplication::sendPostedEvents(nullptr, QEvent::DeferredDelete);
    return 0;
}
