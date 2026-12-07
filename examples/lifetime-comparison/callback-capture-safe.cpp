#include <QCoreApplication>
#include <QEvent>
#include <QMetaObject>
#include <QObject>
#include <QPointer>

int main(int argc, char** argv)
{
    QCoreApplication app(argc, argv);
    QObject context;
    auto* object = new QObject;
    QPointer<QObject> captured = object;
    QMetaObject::invokeMethod(&context, [captured] {
        if (captured)
            captured->parent();
    }, Qt::QueuedConnection);
    delete object;
    QCoreApplication::sendPostedEvents(&context, QEvent::MetaCall);
    return 0;
}
