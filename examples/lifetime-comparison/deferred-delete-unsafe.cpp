#include <QCoreApplication>
#include <QEvent>
#include <QObject>

int main(int argc, char** argv)
{
    QCoreApplication app(argc, argv);
    auto* object = new QObject;
    object->deleteLater();
    QCoreApplication::sendPostedEvents(nullptr, QEvent::DeferredDelete);
    object->parent();
    return 0;
}
